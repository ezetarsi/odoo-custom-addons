# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
import base64
import io
import os
import re
import time
import logging
import tempfile
import urllib.parse
import socket
import zipfile
import ipaddress
import subprocess
import shutil
from datetime import date
from calendar import monthrange
from psycopg2.extras import execute_values
_logger = logging.getLogger(__name__)

try:
    import requests
except Exception:
    requests = None


COMPANY_IDS = [2, 3, 4]
PADRON_RET_FILENAME = "PadronRGSRet"
PADRON_PER_FILENAME = "PadronRGSPer"


class ImportAfipArbaWizard(models.TransientModel):
    _name = 'import.afip.arba.wizard'
    _description = 'Wizard: Importar Alicuotas AFIP ARBA'

    # ----------------- ORIGEN -----------------
    url = fields.Char('URL de descarga (servidor)')
    month = fields.Selection(
        selection=[(str(i), date(1900, i, 1).strftime('%B')) for i in range(1, 13)],
        string='Mes',
        required=True,
        default=lambda self: str(fields.Date.today().month),
    )
    year = fields.Integer(
        string='Año',
        required=True,
        default=lambda self: fields.Date.today().year,
    )
    delimiter = fields.Char(string='Separador', default=';')
    cuit_index = fields.Integer(string='Indice CUIT', default=4)
    per_ret_index = fields.Integer(string='Indice Percepcion/Retencion', default=8)
    max_download_mb = fields.Integer(string='Máx MB descarga', default=350)
    cliente_name_index = fields.Integer(string='Indice Nombre Cliente (opcional)', default=11)
    _re_digits = re.compile(r"\D+")

    # ----------------- HELPERS NUMERICOS -----------------
    def _norm_cuit(self, v):
        if not v:
            return False
        return self._re_digits.sub("", str(v)) or False

    def _to_float(self, v):
        if v in (None, '', False):
            return 0.0
        try:
            s = str(v).strip()
            # "1.234,56" -> "1234.56"
            if s.count(',') == 1:
                s = s.replace('.', '').replace(',', '.')
            else:
                s = s.replace(',', '.')
            return float(s)
        except Exception:
            return 0.0
        
    def _is_rar_file(self, path):
        try:
            with open(path, "rb") as f:
                sig = f.read(8)
            return sig.startswith(b"Rar!\x1a\x07")  # rar4/rar5
        except Exception:
            return False

    def _update_padron_iibb_batch(self, rows):
        """
        Upsert por cuit + period.

        Formato esperado de rows:
        (
            partner_name,
            cuit,
            perception_arba,
            retention_arba,
            period,
            arba_verified,
            create_uid,
            create_date,
            write_uid,
            write_date
        )

        Importante:
        - Si la fila viene del archivo Per, mandar retention_arba = None.
        - Si la fila viene del archivo Ret, mandar perception_arba = None.
        Así no pisás el otro campo con 0.
        """
        if not rows:
            return {
                "updated": 0,
                "inserted": 0,
                "total": 0,
            }

        cr = self.env.cr

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_arba_batch")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_arba_batch (
                partner_name text,
                cuit varchar,
                perception_arba numeric(16,6),
                retention_arba numeric(16,6),
                period varchar,
                arba_verified boolean,
                create_uid integer,
                create_date timestamp,
                write_uid integer,
                write_date timestamp
            ) ON COMMIT DROP
        """)

        execute_values(cr, """
            INSERT INTO tmp_ar_padron_iibb_arba_batch
            (
                partner_name,
                cuit,
                perception_arba,
                retention_arba,
                period,
                arba_verified,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            VALUES %s
        """, rows, page_size=10000)

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_arba_batch_agg")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_arba_batch_agg AS
            SELECT
                COALESCE(NULLIF(MAX(partner_name), ''), '') AS partner_name,
                cuit,
                MAX(perception_arba) AS perception_arba,
                MAX(retention_arba) AS retention_arba,
                period,
                TRUE AS arba_verified,
                MAX(create_uid) AS create_uid,
                MAX(create_date) AS create_date,
                MAX(write_uid) AS write_uid,
                MAX(write_date) AS write_date
            FROM tmp_ar_padron_iibb_arba_batch
            WHERE cuit IS NOT NULL
            AND cuit <> ''
            AND period IS NOT NULL
            AND period <> ''
            GROUP BY cuit, period
        """)

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_arba_batch_agg_idx
            ON tmp_ar_padron_iibb_arba_batch_agg (cuit, period)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_arba_batch_agg")

        # 1) UPDATE existentes
        cr.execute("""
            UPDATE ar_padron_iibb t
            SET
                partner_name = CASE
                    WHEN COALESCE(s.partner_name, '') <> ''
                    THEN s.partner_name
                    ELSE t.partner_name
                END,
                perception_arba = COALESCE(s.perception_arba, t.perception_arba),
                retention_arba = COALESCE(s.retention_arba, t.retention_arba),
                arba_verified = TRUE,
                write_uid = s.write_uid,
                write_date = s.write_date
            FROM tmp_ar_padron_iibb_arba_batch_agg s
            WHERE t.cuit = s.cuit
            AND t.period = s.period
        """)
        updated = cr.rowcount

        # 2) INSERT faltantes
        cr.execute("""
            INSERT INTO ar_padron_iibb
            (
                partner_name,
                cuit,
                perception_arba,
                retention_arba,
                period,
                arba_verified,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            SELECT
                s.partner_name,
                s.cuit,
                COALESCE(s.perception_arba, 0.0),
                COALESCE(s.retention_arba, 0.0),
                s.period,
                TRUE,
                s.create_uid,
                s.create_date,
                s.write_uid,
                s.write_date
            FROM tmp_ar_padron_iibb_arba_batch_agg s
            WHERE NOT EXISTS (
                SELECT 1
                FROM ar_padron_iibb t
                WHERE t.cuit = s.cuit
                AND t.period = s.period
            )
        """)
        inserted = cr.rowcount

        return {
            "updated": updated,
            "inserted": inserted,
            "total": updated + inserted,
        }
    
    def _get_input_paths(self):
        self.ensure_one()

        target_dir = self._get_download_dir()
        saved_path = self._download_url_to_dir((self.url or '').strip(), target_dir)
        real_data_paths = {
                "per": "/opt/odoo15/afip_iibb/PadronRGSPer052026.TXT",
                "ret": "/opt/odoo15/afip_iibb/PadronRGSRet052026.TXT",
        } 
        #self._extract_if_needed(saved_path, target_dir)

        if not isinstance(real_data_paths, dict):
            raise UserError(_(
                "El archivo descargado no devolvió los dos padrones esperados "
                "(PadronRGSPer y PadronRGSRet)."
            ))

        if "per" not in real_data_paths:
            raise UserError(_("No se encontró el archivo de percepciones: %s") % PADRON_PER_FILENAME)

        if "ret" not in real_data_paths:
            raise UserError(_("No se encontró el archivo de retenciones: %s") % PADRON_RET_FILENAME)

        return real_data_paths, saved_path, target_dir
    
    # ----------------- DOWNLOAD (URL -> DISCO) -----------------
    def _classify_padron_file(self, path):
        name = os.path.basename(path).lower()

        if PADRON_RET_FILENAME.lower() in name:
            return "ret"

        if PADRON_PER_FILENAME.lower() in name:
            return "per"

        return False


    def _pick_extracted_text_file(self, extract_dir):
        candidates = []

        for root, dirnames, filenames in os.walk(extract_dir):
            for fn in filenames:
                fp = os.path.join(root, fn)
                ext = os.path.splitext(fn)[1].lower()

                if ext in (".txt", ".csv", ".dat"):
                    try:
                        candidates.append((os.path.getsize(fp), fp))
                    except Exception:
                        pass

        if not candidates:
            raise UserError(_("RAR extraído, pero no se encontró TXT/CSV/DAT dentro."))

        found = {}

        for size, fp in sorted(candidates, reverse=True):
            kind = self._classify_padron_file(fp)

            if kind and kind not in found:
                found[kind] = fp

        missing = []

        if "ret" not in found:
            missing.append(PADRON_RET_FILENAME)

        if "per" not in found:
            missing.append(PADRON_PER_FILENAME)

        if missing:
            encontrados = "\n".join(os.path.basename(fp) for size, fp in candidates)
            raise UserError(_(
                "No se encontraron los archivos esperados dentro del RAR.\n\n"
                "Faltan: %s\n\n"
                "Archivos encontrados:\n%s"
            ) % (", ".join(missing), encontrados))

        return found

    def _extract_if_needed(self, downloaded_path, target_dir):
        downloaded_path = os.path.realpath(downloaded_path)
        ext = os.path.splitext(downloaded_path)[1].lower()

        # =========================
        # ZIP
        # =========================
        if ext == ".zip" or zipfile.is_zipfile(downloaded_path):
            base = os.path.splitext(os.path.basename(downloaded_path))[0] #evita .zip.zip
            extract_dir = os.path.realpath(
                os.path.join(os.path.realpath(target_dir), f"{base}_extracted")
            )
            os.makedirs(extract_dir, exist_ok=True)

            target_dir_real = os.path.realpath(extract_dir)

            try:
                with zipfile.ZipFile(downloaded_path, "r") as zf:
                    for member in zf.infolist():
                        # evitar carpetas
                        if member.is_dir():
                            continue

                        # evitar zip-slip
                        member_name = member.filename.replace("\\", "/")
                        member_name = os.path.basename(member_name)

                        if not member_name:
                            continue

                        dest_path = os.path.realpath(
                            os.path.join(target_dir_real, member_name)
                        )

                        if not dest_path.startswith(target_dir_real + os.sep):
                            raise UserError(_("ZIP inválido: contiene rutas no permitidas."))

                        with zf.open(member, "r") as src, open(dest_path, "wb") as dst:
                            shutil.copyfileobj(src, dst)

                return self._pick_extracted_text_file(extract_dir)

            except zipfile.BadZipFile:
                raise UserError(_("El archivo descargado no es un ZIP válido."))

        # =========================
        # RAR
        # =========================
        if ext != ".rar" and not self._is_rar_file(downloaded_path):
            return downloaded_path

        unrar = shutil.which("unrar")
        sevenz = shutil.which("7z") or shutil.which("7zz")

        if not unrar and not sevenz:
            raise UserError(_("No se encontró extractor RAR. Instalá: sudo apt-get install unrar"))

        base = os.path.splitext(os.path.basename(downloaded_path))[0]
        extract_dir = os.path.realpath(
            os.path.join(os.path.realpath(target_dir), f"{base}_extracted")
        )
        os.makedirs(extract_dir, exist_ok=True)

        def run(cmd):
            return subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True
            )

        out_unrar = ""

        if unrar:
            cmd = [unrar, "x", "-o+", downloaded_path, extract_dir + os.sep]
            p = run(cmd)
            out_unrar = p.stdout or ""

            if p.returncode == 0:
                return self._pick_extracted_text_file(extract_dir)

        if sevenz:
            cmd = [sevenz, "x", "-y", f"-o{extract_dir}", downloaded_path]
            p = run(cmd)
            out_7z = p.stdout or ""

            if p.returncode == 0:
                return self._pick_extracted_text_file(extract_dir)

            raise UserError(
                _("Error extrayendo RAR.\n\nUNRAR:\n%s\n\n7Z:\n%s")
                % (out_unrar[-1200:], out_7z[-1200:])
            )

        raise UserError(_("Error extrayendo RAR con unrar:\n%s") % (out_unrar[-2000:]))

    def _get_download_dir(self):
        """
        Directorio destino para guardar el TXT descargado.
        - Si existe el parámetro afip_iibb.download_dir lo usa.
        - Si no, usa /opt/odoo15/afip_iibb
        """
        base_dir = '/opt/odoo15/afip_iibb'

        if not base_dir:
            raise UserError(_("No está configurada la ruta de descarga (afip_iibb.download_dir)."))

        base_dir = os.path.realpath(base_dir)

        # Intentar crear si no existe (si el usuario del servicio tiene permisos)
        if not os.path.isdir(base_dir):
            try:
                os.makedirs(base_dir, exist_ok=True)
            except Exception:
                raise UserError(_("La carpeta no existe y no se pudo crear: %s") % base_dir)

        # Test write
        if not os.access(base_dir, os.W_OK):
            raise UserError(_("Odoo no tiene permisos de escritura en: %s") % base_dir)

        return base_dir

    def _sanitize_filename(self, name):
        name = (name or "").strip()
        name = os.path.basename(name)  # evita rutas
        name = re.sub(r"[^a-zA-Z0-9._-]+", "_", name)
        return name or "padron_afip_iibb.txt"

    def _validate_url(self, url):
        """Mitigación SSRF básica + whitelist opcional por dominios."""
        p = urllib.parse.urlparse(url or "")
        if p.scheme not in ("http", "https"):
            raise UserError(_("Solo se permite http/https."))
        if not p.hostname:
            raise UserError(_("URL inválida (sin host)."))

        host = p.hostname.strip().lower()

        # Bloqueo SSRF simple: loopback/privadas/link-local
        try:
            ip = socket.gethostbyname(host)
            ip_obj = ipaddress.ip_address(ip)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local:
                raise UserError(_("Host no permitido (privado/loopback)."))
        except UserError:
            raise
        except Exception:
            raise UserError(_("No se pudo resolver el host."))

        # Whitelist opcional por parámetro:
        # afip_iibb.allowed_domains = drive.google.com,tu-dominio.com
        allowed = (self.env['ir.config_parameter'].sudo().get_param(
            'afip_iibb.allowed_domains', ''
        ) or '').strip()
        if allowed:
            allowed_list = [d.strip().lower() for d in allowed.split(",") if d.strip()]
            ok = (host in allowed_list) or any(host.endswith("." + d) for d in allowed_list)
            if not ok:
                raise UserError(_("Dominio no permitido por configuración del sistema."))

    def _download_url_to_dir(self, url, target_dir):
        """
        Descarga streaming a un archivo en target_dir.
        Guarda atómico: .tmp -> move(final).
        Devuelve final_path (con extensión real: .rar, .txt, etc.)
        """
        self.ensure_one()

        if not requests:
            raise UserError(_("Falta la librería 'requests' en el servidor."))

        url = (url or "").strip()
        self._validate_url(url)

        max_bytes = int((self.max_download_mb or 350) * 1024 * 1024)

        target_dir_real = os.path.realpath(target_dir)
        if not os.path.isdir(target_dir_real):
            os.makedirs(target_dir_real, exist_ok=True)

        # Tmp en el mismo filesystem para move atómico
        fd, tmp_path = tempfile.mkstemp(prefix="afip_iibb_", suffix=".tmp", dir=target_dir_real)
        os.close(fd)

        total = 0
        content_disp = None
        content_type = None
        try:
            with requests.get(url, stream=True, timeout=(10, 300), allow_redirects=True) as r:
                r.raise_for_status()

                content_disp = r.headers.get("Content-Disposition")
                content_type = (r.headers.get("Content-Type") or "").lower()

                cl = r.headers.get("Content-Length")
                if cl and cl.isdigit() and int(cl) > max_bytes:
                    raise UserError(_("El archivo supera el tamaño máximo permitido (%s MB).") % (self.max_download_mb or 350))

                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if total > max_bytes:
                            raise UserError(_("El archivo supera el tamaño máximo permitido (%s MB).") % (self.max_download_mb or 350))
                        f.write(chunk)

            # --- definir extensión real ---
            # 1) intentar por URL
            path = urllib.parse.urlparse(url).path or ""
            url_name = os.path.basename(path)
            url_ext = os.path.splitext(url_name)[1].lower() if url_name else ""

            # 2) intentar por Content-Disposition
            disp_ext = ""
            if content_disp and "filename=" in content_disp.lower():
                # content-disposition: attachment; filename="ARDJU008022026.rar"
                m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', content_disp, flags=re.I)
                if m:
                    fname = os.path.basename(m.group(1).strip())
                    disp_ext = os.path.splitext(fname)[1].lower()

            # 3) fallback por content-type
            type_ext = ""
            if "rar" in content_type:
                type_ext = ".rar"
            elif "zip" in content_type:
                type_ext = ".zip"
            elif "text/plain" in content_type:
                type_ext = ".txt"

            ext = disp_ext or url_ext or type_ext or ".bin"

            stamp = fields.Datetime.now().strftime("%Y%m%d_%H%M%S")
            final_name = self._sanitize_filename(
                f"AFIP_IIBB_{int(self.year):04d}_{int(self.month):02d}_{stamp}{ext}"
            )

            final_path = os.path.realpath(os.path.join(target_dir_real, final_name))
            if not final_path.startswith(target_dir_real + os.sep):
                raise UserError(_("Destino inválido."))

            shutil.move(tmp_path, final_path)
            return final_path 

        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
            raise

    def _get_input_binary_stream(self):
        self.ensure_one()
        # URL
        target_dir = self._get_download_dir()
        saved_path = '/opt/odoo15/afip_iibb/PadronRGS052026.zip'  #self._download_url_to_dir(self.url.strip(), target_dir) #ejemplo 
        real_data_path = self._extract_if_needed(saved_path, target_dir)

        fb = open(real_data_path, "rb")
        return fb, True, real_data_path, saved_path, target_dir

    # ----------------- IMPORT PRINCIPAL -----------------
    def import_data(self):
        self.ensure_one()

        now = fields.Datetime.now()
        uid = self.env.uid
        cr = self.env.cr

        if self.year < 2000 or self.year > 2100:
            raise UserError(_("El año ingresado no es válido."))

        m = int(self.month)
        y = int(self.year)
        tag_id = self.env['account.account.tag'].search([('name', '=', 'Ret/Perc IIBB ARBA')], limit=1)
        if not tag_id:
            return

        from_date = date(y, m, 1)
        to_date = date(y, m, monthrange(y, m)[1])
        period_value = f"{m:02d}-{y:04d}"

        t0 = time.monotonic()

        existing = self.env['ar.padron.iibb'].search_count([
            ('period', '=', period_value)
        ])

        if existing:
            _logger.info(
                "AFIP IIBB ARBA: ya existen %s registros para el período %s. Se actualizarán.",
                existing,
                period_value,
            )

        # 0) Descargar y extraer RAR
        real_data_paths, saved_path, target_dir = self._get_input_paths()

        # 1) CUIT -> partner_id
        partner_rows = self.env['res.partner'].search_read(
            [
                ('vat', '!=', False),
                ('active', '=', True),
                ('type', '=', 'contact'),
            ],
            ['id', 'vat']
        )

        partner_by_cuit = {}

        for r in partner_rows:
            cuit = self._norm_cuit(r.get('vat'))
            if cuit:
                partner_by_cuit.setdefault(cuit, []).append(r['id'])

        _logger.info(
            "AFIP IIBB ARBA: partners con CUIT=%s (%.2fs)",
            len(partner_by_cuit),
            time.monotonic() - t0,
        )

        # 2) Parse de ambos archivos
        delim = self.delimiter or ';'
        cuit_i = int(self.cuit_index)
        per_ret_i = int(self.per_ret_index)
        partner_name_i = int(self.cliente_name_index)

        rates_by_partner = {}  # partner_id -> (percepcion, retencion)

        processed = 0
        matched = 0
        log_each = 200000

        padron_inserted = 0
        padron_updated = 0

        for kind, file_path in [
            ("per", real_data_paths["per"]),
            ("ret", real_data_paths["ret"]),
        ]:
            value_i = per_ret_i
            max_idx = max(cuit_i, value_i)

            batch = []

            _logger.info(
                "AFIP IIBB ARBA: procesando archivo %s como %s",
                file_path,
                "percepciones" if kind == "per" else "retenciones",
            )

            with open(file_path, "r", encoding="latin-1", errors="replace", newline="") as f:
                for line in f:
                    processed += 1

                    if not line:
                        continue

                    parts = line.strip().split(delim)

                    if len(parts) <= max_idx:
                        continue

                    cuit = self._norm_cuit(parts[cuit_i])
                    if not cuit:
                        continue

                    value = self._to_float(parts[value_i])

                    partner_name = ''
                    if len(parts) > partner_name_i:
                        partner_name = str(parts[partner_name_i] or '').strip()

                    if kind == "per":
                        batch.append((
                            partner_name,
                            cuit,
                            value,      # perception_arba
                            None,       # retention_arba no tocar
                            period_value,
                            True,
                            uid,
                            now,
                            uid,
                            now,
                        ))
                    else:
                        batch.append((
                            partner_name,
                            cuit,
                            None,       # perception_arba no tocar
                            value,      # retention_arba
                            period_value,
                            True,
                            uid,
                            now,
                            uid,
                            now,
                        ))

                    #if len(batch) >= 10000:
                    #    result = self._update_padron_iibb_batch(batch)
                    #    padron_inserted += result["inserted"]
                    #    padron_updated += result["updated"]
                    #    batch = []

                    partner_ids = partner_by_cuit.get(cuit)
                    if not partner_ids:
                        continue

                    for pid in partner_ids:
                        old_perc, old_ret = rates_by_partner.get(pid, (0.0, 0.0))
                        if kind == "per":
                            old_perc = value
                        else:
                            old_ret = value
                        rates_by_partner[pid] = (old_perc, old_ret)
                    matched += len(partner_ids)

                    if processed % log_each == 0:
                        _logger.info(
                            "AFIP IIBB ARBA: lineas=%s matches=%s partners_matcheados=%s (%.2fs)",
                            processed,
                            matched,
                            len(rates_by_partner),
                            time.monotonic() - t0,
                        )

            #if batch:
                #result = self._update_padron_iibb_batch(batch)
                #padron_inserted += result["inserted"]
                #padron_updated += result["updated"]

        #padron_saved = padron_inserted + padron_updated

        _logger.info(
            "AFIP IIBB ARBA: parse fin lineas=%s partners_matcheados=%s padron_inserted=%s padron_updated=%s (%.2fs)",
            processed,
            len(rates_by_partner),
            padron_inserted,
            padron_updated,
            time.monotonic() - t0,
        )

        # Limpieza de carpeta extraída
        #try:
        #    if saved_path and target_dir and (saved_path.lower().endswith(".rar") or saved_path.lower().endswith(".zip")):
        #        base = os.path.splitext(os.path.basename(saved_path))[0]
        #        extract_dir = os.path.join(target_dir, f"{base}_extracted")
        #        if os.path.isdir(extract_dir):
        #            shutil.rmtree(extract_dir)
        #except Exception:
        #    _logger.warning("No se pudo limpiar carpeta extraída", exc_info=True)

        if not rates_by_partner:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Sin coincidencias',
                    'message': (
                        "Se importó/actualizó el padrón ARBA, pero no se encontraron CUIT "
                        "del padrón en contactos."
                    ),
                    'type': 'warning',
                    'sticky': True,
                    'timeout': 12000,
                    'next': {'type': 'ir.actions.act_window_close'}
                }
            }

        # 3) Preparar alícuotas por partner + compañía
        sql_rows = []

        for pid, (perc, ret) in rates_by_partner.items():
            for company_id in COMPANY_IDS:
                sql_rows.append((
                    pid,
                    tag_id.id,
                    company_id,
                    from_date,
                    to_date,
                    perc,
                    ret,
                    uid,
                    now,
                    uid,
                    now,
                ))

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_arba_alicuot")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_arba_alicuot (
                partner_id integer,
                tag_id integer,
                company_id integer,
                from_date date,
                to_date date,
                alicuota_percepcion numeric(16,6),
                alicuota_retencion numeric(16,6),
                create_uid integer,
                create_date timestamp,
                write_uid integer,
                write_date timestamp
            ) ON COMMIT DROP
        """)

        execute_values(cr, """
            INSERT INTO tmp_ar_padron_iibb_arba_alicuot
            (
                partner_id,
                tag_id,
                company_id,
                from_date,
                to_date,
                alicuota_percepcion,
                alicuota_retencion,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            VALUES %s
        """, sql_rows, page_size=10000)

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_arba_alicuot_match_idx
            ON tmp_ar_padron_iibb_arba_alicuot
            (partner_id, tag_id, company_id, from_date, to_date)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_arba_alicuot")

        # 4) Actualizar alícuotas existentes
        cr.execute("""
            UPDATE res_partner_arba_alicuot t
            SET
                alicuota_percepcion = s.alicuota_percepcion,
                alicuota_retencion = s.alicuota_retencion,
                write_uid = s.write_uid,
                write_date = s.write_date
            FROM tmp_ar_padron_iibb_arba_alicuot s
            WHERE t.partner_id = s.partner_id
            AND t.tag_id = s.tag_id
            AND t.company_id = s.company_id
            AND t.from_date = s.from_date
            AND t.to_date = s.to_date
        """)
        alicuotas_updated = cr.rowcount

        # 5) Insertar alícuotas faltantes
        cr.execute("""
            INSERT INTO res_partner_arba_alicuot
            (
                partner_id,
                tag_id,
                company_id,
                from_date,
                to_date,
                alicuota_percepcion,
                alicuota_retencion,
                create_uid,
                create_date,
                write_uid,
                write_date
            )
            SELECT
                s.partner_id,
                s.tag_id,
                s.company_id,
                s.from_date,
                s.to_date,
                s.alicuota_percepcion,
                s.alicuota_retencion,
                s.create_uid,
                s.create_date,
                s.write_uid,
                s.write_date
            FROM tmp_ar_padron_iibb_arba_alicuot s
            WHERE NOT EXISTS (
                SELECT 1
                FROM res_partner_arba_alicuot t
                WHERE t.partner_id = s.partner_id
                AND t.tag_id = s.tag_id
                AND t.company_id = s.company_id
                AND t.from_date = s.from_date
                AND t.to_date = s.to_date
            )
        """)
        alicuotas_inserted = cr.rowcount

        _logger.info(
            "AFIP IIBB ARBA: alicuotas_inserted=%s alicuotas_updated=%s padron_inserted=%s padron_updated=%s (%.2fs)",
            alicuotas_inserted,
            alicuotas_updated,
            padron_inserted,
            padron_updated,
            time.monotonic() - t0,
        )

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Importación completada',
                'message': (
                    "Se importó el padrón ARBA de percepciones y retenciones.\n"
                    #f"Padrón creados: {padron_inserted}\n"
                    #f"Padrón actualizados: {padron_updated}\n"
                    #f"Total padrón procesado: {padron_saved}\n"
                    f"Alícuotas creadas: {alicuotas_inserted}\n"
                    f"Alícuotas actualizadas: {alicuotas_updated}"
                ),
                'type': 'success',
                'sticky': True,
                'timeout': 20000,
                'next': {'type': 'ir.actions.act_window_close'}
            }
        }
        
    def import_data_padron(self):
        return False
        # self.ensure_one()
        # now = fields.Datetime.now()
        # uid = self.env.uid
        # cr = self.env.cr

        # if self.year < 2000 or self.year > 2100:
        #     raise UserError(_("El año ingresado no es válido."))

        # m = int(self.month)
        # y = int(self.year)
        # from_date = date(y, m, 1)
        # to_date = date(y, m, monthrange(y, m)[1])
        # period_value = f"{m:02d}-{y:04d}"
        # t0 = time.monotonic()
        # # 0) Descargar y extraer RAR
        # real_data_paths, saved_path, target_dir = self._get_input_paths()
        # # 2) Parse de ambos archivos
        # delim = self.delimiter or ';'
        # cuit_i = int(self.cuit_index)
        # per_ret_i = int(self.per_ret_index)
        # partner_name_i = int(self.cliente_name_index)

        # rates_by_partner = {}  # partner_id -> (percepcion, retencion)

        # processed = 0
        # matched = 0
        # log_each = 200000

        # padron_inserted = 0
        # padron_updated = 0

        # for kind, file_path in [("per", real_data_paths["per"]), ("ret", real_data_paths["ret"])]:
        #     value_i = per_ret_i
        #     max_idx = max(cuit_i, value_i)
        #     batch = []
        #     with open(file_path, "r", encoding="latin-1", errors="replace", newline="") as f:
        #         for line in f:
        #             processed += 1

        #             if not line:
        #                 continue

        #             parts = line.strip().split(delim)

        #             if len(parts) <= max_idx:
        #                 continue

        #             cuit = self._norm_cuit(parts[cuit_i])
        #             if not cuit:
        #                 continue

        #             value = self._to_float(parts[value_i])

        #             partner_name = ''
        #             if len(parts) > partner_name_i:
        #                 partner_name = str(parts[partner_name_i] or '').strip()

        #             if kind == "per":
        #                 batch.append((
        #                     partner_name,
        #                     cuit,
        #                     value,      # perception_arba
        #                     None,       # retention_arba no tocar
        #                     period_value,
        #                     True,
        #                     uid,
        #                     now,
        #                     uid,
        #                     now,
        #                 ))
        #             else:
        #                 batch.append((
        #                     partner_name,
        #                     cuit,
        #                     None,       # perception_arba no tocar
        #                     value,      # retention_arba
        #                     period_value,
        #                     True,
        #                     uid,
        #                     now,
        #                     uid,
        #                     now,
        #                 ))

        #             #if len(batch) >= 10000:
        #             #    result = self._update_padron_iibb_batch(batch)
        #             #    padron_inserted += result["inserted"]
        #             #    padron_updated += result["updated"]
        #             #    batch = []

        #             partner_ids = partner_by_cuit.get(cuit)
        #             if not partner_ids:
        #                 continue

        #             for pid in partner_ids:
        #                 old_perc, old_ret = rates_by_partner.get(pid, (0.0, 0.0))
        #                 if kind == "per":
        #                     old_perc = value
        #                 else:
        #                     old_ret = value
        #                 rates_by_partner[pid] = (old_perc, old_ret)
        #             matched += len(partner_ids)

        #             if processed % log_each == 0:
        #                 _logger.info(
        #                     "AFIP IIBB ARBA: lineas=%s matches=%s partners_matcheados=%s (%.2fs)",
        #                     processed,
        #                     matched,
        #                     len(rates_by_partner),
        #                     time.monotonic() - t0,
        #                 )

        #     #if batch:
        #         #result = self._update_padron_iibb_batch(batch)
        #         #padron_inserted += result["inserted"]
        #         #padron_updated += result["updated"]

        # #padron_saved = padron_inserted + padron_updated

        # _logger.info(
        #     "AFIP IIBB ARBA: parse fin lineas=%s partners_matcheados=%s padron_inserted=%s padron_updated=%s (%.2fs)",
        #     processed,
        #     len(rates_by_partner),
        #     padron_inserted,
        #     padron_updated,
        #     time.monotonic() - t0,
        # )

        # # Limpieza de carpeta extraída
        # #try:
        # #    if saved_path and target_dir and (saved_path.lower().endswith(".rar") or saved_path.lower().endswith(".zip")):
        # #        base = os.path.splitext(os.path.basename(saved_path))[0]
        # #        extract_dir = os.path.join(target_dir, f"{base}_extracted")
        # #        if os.path.isdir(extract_dir):
        # #            shutil.rmtree(extract_dir)
        # #except Exception:
        # #    _logger.warning("No se pudo limpiar carpeta extraída", exc_info=True)

        # if not rates_by_partner:
        #     return {
        #         'type': 'ir.actions.client',
        #         'tag': 'display_notification',
        #         'params': {
        #             'title': 'Sin coincidencias',
        #             'message': (
        #                 "Se importó/actualizó el padrón ARBA, pero no se encontraron CUIT "
        #                 "del padrón en contactos."
        #             ),
        #             'type': 'warning',
        #             'sticky': True,
        #             'timeout': 12000,
        #             'next': {'type': 'ir.actions.act_window_close'}
        #         }
        #     }

        # # 3) Preparar alícuotas por partner + compañía
        # sql_rows = []

        # for pid, (perc, ret) in rates_by_partner.items():
        #     sql_rows.append((
        #         pid,
        #         tag_id.id,

        #         from_date,
        #         to_date,
        #         perc,
        #         ret,
        #         uid,
        #         now,
        #         uid,
        #         now,
        #     ))
        # cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_arba_alicuot_extra")
        # cr.execute("""
        #     CREATE TEMP TABLE tmp_ar_padron_iibb_arba_alicuot_extra (
        #         cuit integer,
        #         period varchar,
        #         retention_arba float,
        #         perception_arba float,
        #         arba_verifield boolean,
        #         create_date timestamp,
        #         write_uid integer,
        #         write_date timestamp
        #     ) ON COMMIT DROP
        # """)

        # execute_values(cr, """
        #     INSERT INTO tmp_ar_padron_iibb_arba_alicuot_extra
        #     (
        #         cuit,
        #         period,
        #         retention_arba,
        #         perception_arba,
        #         arba_verifield,
        #         create_date,
        #         write_uid,
        #         write_date
        #     )
        #     VALUES %s
        # """, sql_rows, page_size=10000)
        #         to_date,
        #         alicuota_percepcion,
        #         alicuota_retencion,
        #         create_uid,
        #         create_date,
        #         write_uid,
        #         write_date
        #     )
        #     VALUES %s
        # """, sql_rows, page_size=10000)

        # cr.execute("""
        #     CREATE INDEX tmp_ar_padron_iibb_arba_alicuot_match_idx
        #     ON tmp_ar_padron_iibb_arba_alicuot
        #     (partner_id, tag_id, company_id, from_date, to_date)
        # """)
        # cr.execute("ANALYZE tmp_ar_padron_iibb_arba_alicuot")

        # # 4) Actualizar alícuotas existentes
        # cr.execute("""
        #     UPDATE res_partner_arba_alicuot t
        #     SET
        #         alicuota_percepcion = s.alicuota_percepcion,
        #         alicuota_retencion = s.alicuota_retencion,
        #         write_uid = s.write_uid,
        #         write_date = s.write_date
        #     FROM tmp_ar_padron_iibb_arba_alicuot s
        #     WHERE t.partner_id = s.partner_id
        #     AND t.tag_id = s.tag_id
        #     AND t.company_id = s.company_id
        #     AND t.from_date = s.from_date
        #     AND t.to_date = s.to_date
        # """)
        # alicuotas_updated = cr.rowcount

        # # 5) Insertar alícuotas faltantes
        # cr.execute("""
        #     INSERT INTO res_partner_arba_alicuot
        #     (
        #         partner_id,
        #         tag_id,
        #         company_id,
        #         from_date,
        #         to_date,
        #         alicuota_percepcion,
        #         alicuota_retencion,
        #         create_uid,
        #         create_date,
        #         write_uid,
        #         write_date
        #     )
        #     SELECT
        #         s.partner_id,
        #         s.tag_id,
        #         s.company_id,
        #         s.from_date,
        #         s.to_date,
        #         s.alicuota_percepcion,
        #         s.alicuota_retencion,
        #         s.create_uid,
        #         s.create_date,
        #         s.write_uid,
        #         s.write_date
        #     FROM tmp_ar_padron_iibb_arba_alicuot s
        #     WHERE NOT EXISTS (
        #         SELECT 1
        #         FROM res_partner_arba_alicuot t
        #         WHERE t.partner_id = s.partner_id
        #         AND t.tag_id = s.tag_id
        #         AND t.company_id = s.company_id
        #         AND t.from_date = s.from_date
        #         AND t.to_date = s.to_date
        #     )
        # """)
        # alicuotas_inserted = cr.rowcount

        # _logger.info(
        #     "AFIP IIBB ARBA: alicuotas_inserted=%s alicuotas_updated=%s padron_inserted=%s padron_updated=%s (%.2fs)",
        #     alicuotas_inserted,
        #     alicuotas_updated,
        #     padron_inserted,
        #     padron_updated,
        #     time.monotonic() - t0,
        # )

        # return {
        #     'type': 'ir.actions.client',
        #     'tag': 'display_notification',
        #     'params': {
        #         'title': 'Importación completada',
        #         'message': (
        #             "Se importó el padrón ARBA de percepciones y retenciones.\n"
        #             #f"Padrón creados: {padron_inserted}\n"
        #             #f"Padrón actualizados: {padron_updated}\n"
        #             #f"Total padrón procesado: {padron_saved}\n"
        #             f"Alícuotas creadas: {alicuotas_inserted}\n"
        #             f"Alícuotas actualizadas: {alicuotas_updated}"
        #         ),
        #         'type': 'success',
        #         'sticky': True,
        #         'timeout': 20000,
        #         'next': {'type': 'ir.actions.act_window_close'}
        #     }
        # }
                
        
        
        

        
# # -*- coding: utf-8 -*-
# from odoo import models, fields, api, _
# from psycopg2.extras import execute_values
# from odoo.exceptions import UserError
# from datetime import date
# from calendar import monthrange
# from pyafipws.iibb import IIBB
# import logging

# _logger = logging.getLogger(__name__)

# ARBA_PROD_URL = "https://dfe.arba.gov.ar/DomicilioElectronico/SeguridadCliente/dfeServicioConsulta.do"
# COMPANY_IDS = [2, 3, 4]
# USUARIO_ARBA = "30708077034"
# CONTRASENA_ARBA = "Funtoys0205"


# class ImportAfipArbaWizard(models.TransientModel):
#     _name = 'import.afip.arba.wizard'
#     _description = 'Wizard: Importar Alicuotas AFIP ARBA'

#     month = fields.Selection(
#         selection=[(str(i), date(1900, i, 1).strftime('%B')) for i in range(1, 13)],
#         string='Mes',
#         required=True,
#         default=lambda self: str(fields.Date.today().month),
#     )
#     year = fields.Integer(
#         string='Año',
#         required=True,
#         default=lambda self: fields.Date.today().year,
#     )

    
#     #HELPER METHODS
#     def _to_float_ar(self, value):
#         if value in (False, None, ''):
#             return 0.0
#         value = str(value).strip()
#         if ',' in value and '.' in value:
#             value = value.replace('.', '').replace(',', '.')
#         elif ',' in value:
#             value = value.replace(',', '.')
#         try:
#             return float(value)
#         except Exception:
#             return 0.0

#     def _get_padron_map_sql(self, cuits, period):
#         """
#         Trae padrón solo para los CUITs necesarios.
#         """
#         self.ensure_one()

#         if not cuits:
#             return {}

#         cr = self.env.cr

#         cr.execute("""
#             SELECT DISTINCT ON (cuit)
#                 id,
#                 cuit,
#                 perception_arba,
#                 retention_arba,
#                 arba_verified
#             FROM ar_padron_iibb
#             WHERE period = %s
#             AND cuit = ANY(%s)
#             ORDER BY cuit, write_date DESC NULLS LAST, id DESC
#         """, (period, list(cuits)))

#         result = {}

#         for rec_id, cuit, perception_arba, retention_arba, arba_verified in cr.fetchall():
#             result[cuit] = {
#                 "id": rec_id,
#                 "cuit": cuit,
#                 "perception_arba": perception_arba or 0.0,
#                 "retention_arba": retention_arba or 0.0,
#                 "arba_verified": bool(arba_verified),
#             }

#         return result

#     def _get_existing_arba_alicuot_keys_sql(self, partner_ids, company_ids, desde, hasta, tag_arba_id):
#         """
#         Devuelve set de claves existentes:
#         (partner_id, company_id, tag_id)
#         """
#         self.ensure_one()

#         if not partner_ids:
#             return set()

#         cr = self.env.cr

#         cr.execute("""
#             SELECT partner_id, company_id, tag_id
#             FROM res_partner_arba_alicuot
#             WHERE partner_id = ANY(%s)
#             AND company_id = ANY(%s)
#             AND from_date = %s
#             AND to_date = %s
#             AND tag_id = %s
#         """, (
#             list(partner_ids),
#             list(company_ids),
#             desde,
#             hasta,
#             tag_arba_id,
#         ))

#         return {
#             (partner_id, company_id, tag_id)
#             for partner_id, company_id, tag_id in cr.fetchall()
#         }

#     def _create_missing_padron_pending_sql(self, missing_cuits, period):
#         """
#         Crea en ar_padron_iibb los CUITs faltantes como pendientes de verificar.
#         Así el cron los toma después.
#         """
#         self.ensure_one()

#         if not missing_cuits:
#             return 0

#         cr = self.env.cr
#         uid = int(self.env.uid)

#         rows = [(cuit, period) for cuit in sorted(set(missing_cuits))]

#         execute_values(cr, """
#             INSERT INTO ar_padron_iibb (
#                 cuit,
#                 period,
#                 perception_arba,
#                 retention_arba,
#                 perception_agip,
#                 retention_agip,
#                 arba_verified,
#                 create_uid,
#                 create_date,
#                 write_uid,
#                 write_date
#             )
#             SELECT
#                 v.cuit,
#                 v.period,
#                 0.0,
#                 0.0,
#                 0.0,
#                 0.0,
#                 FALSE,
#                 %s,
#                 NOW(),
#                 %s,
#                 NOW()
#             FROM (VALUES %s) AS v(cuit, period)
#             WHERE NOT EXISTS (
#                 SELECT 1
#                 FROM ar_padron_iibb p
#                 WHERE p.cuit = v.cuit
#                 AND p.period = v.period
#             )
#         """ % (uid, uid, "%s"), rows, page_size=1000)

#         return cr.rowcount

#     def _get_company_partners_by_cuit(self):
#         """
#         Devuelve:
#         {
#             '30708077034': [partner_id_1, partner_id_2],
#             ...
#         }

#         Solo partners activos, empresa, con CUIT válido.
#         """
#         self.ensure_one()
#         cr = self.env.cr

#         cr.execute("""
#             SELECT
#                 id,
#                 name,
#                 vat,
#                 regexp_replace(COALESCE(vat, ''), '[^0-9]', '', 'g') AS cuit
#             FROM res_partner
#             WHERE active IS TRUE
#             AND is_company IS TRUE
#             AND COALESCE(vat, '') <> ''
#         """)

#         partners_by_cuit = {}
#         invalid_partners = []
#         all_partner_ids = []

#         for partner_id, name, vat, cuit in cr.fetchall():
#             if not cuit or not cuit.isdigit() or len(cuit) != 11:
#                 invalid_partners.append(
#                     "Partner %s tiene CUIT inválido: %s" % (name, vat)
#                 )
#                 continue

#             partners_by_cuit.setdefault(cuit, [])
#             partners_by_cuit[cuit].append(partner_id)
#             all_partner_ids.append(partner_id)

#         return partners_by_cuit, all_partner_ids, invalid_partners


#     #ACTION PRINCIPAL
#     def action_consultar_arba_iibb(self):
#         self.ensure_one()

#         hoy = date(int(self.year), int(self.month), 1)
#         desde = hoy.replace(day=1)
#         hasta = hoy.replace(day=monthrange(hoy.year, hoy.month)[1])
#         period = "%02d-%04d" % (hoy.month, hoy.year)

#         tag_arba = self.env['account.account.tag'].search([
#             ('name', '=', 'Ret/Perc IIBB ARBA')
#         ], limit=1)

#         if not tag_arba:
#             raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'."))

#         #traer todos los clientes con CUIT válido, aunque no estén en padrón, para luego comparar con el padrón y crear pendientes si faltan. Así el proceso es más rápido porque se limita a los clientes que realmente tenemos, y no a todos los CUITs que hay en ARBA.
#         partner_ids = self.env['res.partner'].search([
#             ('active', '=', True),
#             ('is_company', '=', True),
#             ('vat', '!=', ''),
#         ])
        
#         for partner in partner_ids:
#             cuit = ''.join(filter(str.isdigit, partner.vat or ''))

#             if len(cuit) != 11:
#                 continue
#             _logger.info("Actualizando IIBB para partner %s (CUIT %s)", partner.name, cuit)
#             partner.update_iibb()
            
#         return {
#             'type': 'ir.actions.act_window',
#             'name': _('Consulta ARBA IIBB'),
#             'res_model': 'res.partner',
#             'view_mode': 'tree,form',
#             'domain': [('id', 'in', partner_ids.ids)],
#         }   
        