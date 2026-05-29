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
    archive = fields.Binary(
        string='Archivo a importar',
        required=False,
        help=(
            "Archivo ZIP o RAR descargado desde ARBA.\n"
            "Primero se guarda y descomprime, luego se importa."
        )
    )

    url_archive = fields.Char(string='Archivo guardado', readonly=True)
    url_per_file = fields.Char(string='Archivo percepciones', readonly=True)
    url_ret_file = fields.Char(string='Archivo retenciones', readonly=True)
    extract_dir = fields.Char(string='Carpeta descomprimida', readonly=True)
    state = fields.Selection(
        selection=[
            ('draft', 'Borrador'),
            ('prepared', 'Archivo preparado'),
        ],
        string='Estado',
        default='draft',
        readonly=True,
    )
    max_file_mb = fields.Integer(string='Máx MB archivo', default=350)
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
    _re_digits = re.compile(r"\D+")
    delimiter = fields.Char(string='Separador', default=';')
    cuit_index = fields.Integer(string='Indice CUIT', default=4)
    per_ret_index = fields.Integer(string='Indice Percepcion-Retencion', default=8)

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
        
    def _unique_path(self, directory, filename):
        directory = os.path.realpath(directory)
        filename = self._sanitize_filename(filename)

        base, ext = os.path.splitext(filename)

        final_path = os.path.realpath(os.path.join(directory, filename))

        if not final_path.startswith(directory + os.sep):
            raise UserError(_("Destino inválido."))

        if not os.path.exists(final_path):
            return final_path

        counter = 1

        while True:
            candidate = "%s_%s%s" % (base, counter, ext)
            candidate_path = os.path.realpath(os.path.join(directory, candidate))

            if not candidate_path.startswith(directory + os.sep):
                raise UserError(_("Destino inválido."))

            if not os.path.exists(candidate_path):
                return candidate_path

            counter += 1
            

    # ----------------- DOWNLOAD (URL -> DISCO) -----------------
    def _save_uploaded_archive_to_dir(self, target_dir):
        """
        Guarda el archivo subido desde el wizard en /opt/odoo15/afip_iibb.
        No usa nombre de archivo desde la interfaz.
        Genera un nombre interno automático.
        """
        self.ensure_one()

        if not self.archive:
            raise UserError(_("Debe subir un archivo ZIP, RAR o TXT."))

        target_dir_real = os.path.realpath(target_dir)
        if not os.path.isdir(target_dir_real):
            os.makedirs(target_dir_real, exist_ok=True)

        if not os.access(target_dir_real, os.W_OK):
            raise UserError(_("Odoo no tiene permisos de escritura en: %s") % target_dir_real)

        try:
            content = base64.b64decode(self.archive)
        except Exception:
            raise UserError(_("No se pudo leer el archivo subido."))

        # Detectar extensión por firma del archivo, no por nombre.
        if content.startswith(b"PK\x03\x04"):
            ext = ".zip"
        elif content.startswith(b"Rar!\x1a\x07"):
            ext = ".rar"
        else:
            # Puede ser TXT/CSV/DAT directo.
            ext = ".txt"

        stamp = fields.Datetime.now().strftime("%Y%m%d_%H%M%S")
        final_name = "AFIP_IIBB_%04d_%02d_%s%s" % (
            int(self.year),
            int(self.month),
            stamp,
            ext,
        )

        final_path = self._unique_path(target_dir_real, final_name)
        if not final_path.startswith(target_dir_real + os.sep):
            raise UserError(_("Destino inválido."))

        fd, tmp_path = tempfile.mkstemp(
            prefix="afip_iibb_upload_",
            suffix=".tmp",
            dir=target_dir_real,
        )
        os.close(fd)

        try:
            with open(tmp_path, "wb") as f:
                f.write(content)
            shutil.move(tmp_path, final_path)
            _logger.warning(
                "AFIP IIBB ARBA: archivo subido guardado en %s",
                final_path,
            )
            return final_path

        except Exception:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except Exception:
                    pass
            raise

    def _check_path_inside_target_dir(self, path, target_dir):
        path_real = os.path.realpath(path or "")
        target_dir_real = os.path.realpath(target_dir)
        if not path_real.startswith(target_dir_real + os.sep):
            raise UserError(_("Ruta inválida fuera del directorio permitido: %s") % path)

        return path_real

    def _classify_padron_file(self, path):
        name = os.path.basename(path).lower()

        if re.match(r"^padronrgsret\d*.*\.(txt|csv|dat)$", name):
            return "ret"

        if re.match(r"^padronrgsper\d*.*\.(txt|csv|dat)$", name):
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
                "No se encontraron los archivos esperados dentro del archivo comprimido.\n\n"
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

        if not os.access(base_dir, os.W_OK):
            raise UserError(_("Odoo no tiene permisos de escritura en: %s") % base_dir)
        return base_dir

    def _sanitize_filename(self, name):
        name = (name or "").strip()
        name = os.path.basename(name)  # evita rutas
        name = re.sub(r"[^a-zA-Z0-9._-]+", "_", name)
        return name or "padron_afip_iibb.txt"

    def _update_padron_iibb_batch(self, rows):
        """
        Inserta/actualiza ar_padron_iibb en lote.
        rows:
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
            write_date,
        )
        """
        if not rows:
            return {
                "inserted": 0,
                "updated": 0,
            }

        cr = self.env.cr

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_batch")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_batch (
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
            INSERT INTO tmp_ar_padron_iibb_batch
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

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_batch_idx
            ON tmp_ar_padron_iibb_batch (cuit, period)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_batch")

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
            FROM tmp_ar_padron_iibb_batch s
            WHERE t.cuit = s.cuit
            AND t.period = s.period
        """)
        updated = cr.rowcount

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
                COALESCE(s.partner_name, ''),
                s.cuit,
                COALESCE(s.perception_arba, 0.0),
                COALESCE(s.retention_arba, 0.0),
                s.period,
                TRUE,
                s.create_uid,
                s.create_date,
                s.write_uid,
                s.write_date
            FROM tmp_ar_padron_iibb_batch s
            WHERE NOT EXISTS (
                SELECT 1
                FROM ar_padron_iibb t
                WHERE t.cuit = s.cuit
                AND t.period = s.period
            )
        """)
        inserted = cr.rowcount
        
        _logger.warning(
            "AFIP IIBB ARBA: batch insert/update padron iibb: inserted=%s updated=%s",
            inserted,
            updated,
        )

        return {
            "inserted": inserted,
            "updated": updated,
        }

    def _get_prepared_input_paths(self):
        """
        Devuelve los TXT ya preparados por el botón 1.
        No guarda archivo.
        No descomprime.
        """
        self.ensure_one()

        target_dir = self._get_download_dir()
        target_dir_real = os.path.realpath(target_dir)

        if not self.url_archive:
            raise UserError(_("Primero debe guardar y descomprimir el archivo."))

        if not self.url_per_file:
            raise UserError(_("No está definida la ruta del archivo de percepciones."))

        if not self.url_ret_file:
            raise UserError(_("No está definida la ruta del archivo de retenciones."))

        saved_path = self._check_path_inside_target_dir(self.url_archive, target_dir_real)
        per_path = self._check_path_inside_target_dir(self.url_per_file, target_dir_real)
        ret_path = self._check_path_inside_target_dir(self.url_ret_file, target_dir_real)

        if not os.path.isfile(saved_path):
            raise UserError(_("No existe el archivo guardado: %s") % saved_path)

        if not os.path.isfile(per_path):
            raise UserError(_("No existe el archivo de percepciones: %s") % per_path)

        if not os.path.isfile(ret_path):
            raise UserError(_("No existe el archivo de retenciones: %s") % ret_path)

        real_data_paths = {
            "per": per_path,
            "ret": ret_path,
        }

        return real_data_paths, saved_path, target_dir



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

        tag_id = self.env['account.account.tag'].search([
            ('name', '=', 'Ret/Perc IIBB ARBA')
        ], limit=1)

        if not tag_id:
            raise UserError(_(
                "No se encontró el tag 'Ret/Perc IIBB ARBA'. "
                "Crealo primero en Contabilidad > Configuración > Etiquetas."
            ))

        from_date = date(y, m, 1)
        to_date = date(y, m, monthrange(y, m)[1])
        period_value = f"{m:02d}-{y:04d}"
        t0 = time.monotonic()

        real_data_paths, saved_path, target_dir = self._get_prepared_input_paths()

        delim = self.delimiter or ';'
        cuit_i = int(self.cuit_index)
        per_ret_i = int(self.per_ret_index)
        max_idx = max(cuit_i, per_ret_i)

        processed = 0
        inserted_rows_tmp = 0
        batch_size = 50000

        # ==========================================================
        # 1) STAGE TEMPORAL: acá cargamos TODO el padrón
        # ==========================================================
        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_stage")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_stage (
                cuit varchar,
                period varchar,
                perception_arba numeric(16,6),
                retention_arba numeric(16,6)
            ) ON COMMIT DROP
        """)

        def flush_stage(rows):
            if not rows:
                return 0

            execute_values(cr, """
                INSERT INTO tmp_ar_padron_iibb_stage
                (
                    cuit,
                    period,
                    perception_arba,
                    retention_arba
                )
                VALUES %s
            """, rows, page_size=10000)

            return len(rows)

        # ==========================================================
        # 2) Leer TXT, pero SOLO insertar en temporal
        #    No actualizar tablas reales dentro del loop
        # ==========================================================
        for kind, file_path in [
            ("per", real_data_paths["per"]),
            ("ret", real_data_paths["ret"]),
        ]:
            batch = []

            _logger.warning(
                "AFIP IIBB ARBA: leyendo archivo %s como %s",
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

                    value = self._to_float(parts[per_ret_i])
                    if value == 0.0:#ejemplo de valor 0.0: "000.000,00" o "" o "0"
                        continue

                    if kind == "per":
                        batch.append((
                            cuit,
                            period_value,
                            value,
                            None,
                        ))
                    else:
                        batch.append((
                            cuit,
                            period_value,
                            None,
                            value,
                        ))

                    if len(batch) >= batch_size:
                        inserted_rows_tmp += flush_stage(batch)
                        batch = []

                    if processed % 500000 == 0:
                        _logger.warning(
                            "AFIP IIBB ARBA: leídas=%s stage_insertadas=%s tiempo=%.2fs",
                            processed,
                            inserted_rows_tmp,
                            time.monotonic() - t0,
                        )

            if batch:
                inserted_rows_tmp += flush_stage(batch)

        _logger.warning(
            "AFIP IIBB ARBA: fin lectura TXT lineas=%s stage_insertadas=%s tiempo=%.2fs",
            processed,
            inserted_rows_tmp,
            time.monotonic() - t0,
        )

        # ==========================================================
        # 3) Consolidar PER + RET por CUIT/período
        # ==========================================================
        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_stage_idx
            ON tmp_ar_padron_iibb_stage (cuit, period)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_stage")

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_final")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_final AS
            SELECT
                cuit,
                period,
                COALESCE(MAX(perception_arba), 0.0) AS perception_arba,
                COALESCE(MAX(retention_arba), 0.0) AS retention_arba
            FROM tmp_ar_padron_iibb_stage
            WHERE cuit IS NOT NULL
            AND cuit <> ''
            AND period IS NOT NULL
            AND period <> ''
            GROUP BY cuit, period
            HAVING COALESCE(MAX(perception_arba), 0.0) <> 0.0
                OR COALESCE(MAX(retention_arba), 0.0) <> 0.0
        """)

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_final_idx
            ON tmp_ar_padron_iibb_final (cuit, period)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_final")

        cr.execute("SELECT COUNT(*) FROM tmp_ar_padron_iibb_final")
        total_final = cr.fetchone()[0] or 0

        _logger.warning(
            "AFIP IIBB ARBA: final consolidado=%s tiempo=%.2fs",
            total_final,
            time.monotonic() - t0,
        )

        # ==========================================================
        # 4) Actualizar ar_padron_iibb UNA SOLA VEZ
        # ==========================================================
        cr.execute("""
            UPDATE ar_padron_iibb t
            SET
                perception_arba = s.perception_arba,
                retention_arba = s.retention_arba,
                arba_verified = TRUE,
                write_uid = %s,
                write_date = %s
            FROM tmp_ar_padron_iibb_final s
            WHERE t.cuit = s.cuit
            AND t.period = s.period
        """, (uid, now))
        padron_updated = cr.rowcount

        # ==========================================================
        # 5) Insertar faltantes UNA SOLA VEZ
        # ==========================================================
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
                '',
                s.cuit,
                s.perception_arba,
                s.retention_arba,
                s.period,
                TRUE,
                %s,
                %s,
                %s,
                %s
            FROM tmp_ar_padron_iibb_final s
            WHERE NOT EXISTS (
                SELECT 1
                FROM ar_padron_iibb t
                WHERE t.cuit = s.cuit
                AND t.period = s.period
            )
        """, (uid, now, uid, now))
        padron_inserted = cr.rowcount

        padron_saved = padron_inserted + padron_updated

        _logger.warning(
            "AFIP IIBB ARBA: padron_inserted=%s padron_updated=%s tiempo=%.2fs",
            padron_inserted,
            padron_updated,
            time.monotonic() - t0,
        )

        # ==========================================================
        # 6) Buscar partners por CUIT desde SQL, no desde Python
        # ==========================================================
        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_partner")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_partner AS
            SELECT
                rp.id AS partner_id,
                f.perception_arba,
                f.retention_arba
            FROM res_partner rp
            JOIN tmp_ar_padron_iibb_final f
            ON regexp_replace(COALESCE(rp.vat, ''), '\\D', '', 'g') = f.cuit
            WHERE rp.vat IS NOT NULL
            AND rp.active = TRUE
            AND rp.type = 'contact'
        """)

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_partner_idx
            ON tmp_ar_padron_iibb_partner (partner_id)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_partner")

        cr.execute("SELECT COUNT(*) FROM tmp_ar_padron_iibb_partner")
        matched_partners = cr.fetchone()[0] or 0

        if not matched_partners:
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': 'Sin coincidencias en contactos',
                    'message': (
                        "Se importó/actualizó el padrón ARBA, pero no se encontraron CUIT "
                        "del padrón en contactos.\n"
                        f"Padrón creados: {padron_inserted}\n"
                        f"Padrón actualizados: {padron_updated}\n"
                        f"Total padrón procesado: {padron_saved}"
                    ),
                    'type': 'warning',
                    'sticky': True,
                    'timeout': 20000,
                    'next': {'type': 'ir.actions.act_window_close'}
                }
            }

        # ==========================================================
        # 7) Compañías temporales
        # ==========================================================
        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_company")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_company (
                company_id integer
            ) ON COMMIT DROP
        """)

        execute_values(cr, """
            INSERT INTO tmp_ar_padron_iibb_company (company_id)
            VALUES %s
        """, [(cid,) for cid in COMPANY_IDS])

        # ==========================================================
        # 8) Preparar alícuotas por partner + compañía
        # ==========================================================
        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_arba_alicuot")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_arba_alicuot AS
            SELECT
                p.partner_id,
                %s::integer AS tag_id,
                c.company_id,
                %s::date AS from_date,
                %s::date AS to_date,
                p.perception_arba::numeric(16,6) AS alicuota_percepcion,
                p.retention_arba::numeric(16,6) AS alicuota_retencion,
                %s::integer AS create_uid,
                %s::timestamp AS create_date,
                %s::integer AS write_uid,
                %s::timestamp AS write_date
            FROM tmp_ar_padron_iibb_partner p
            CROSS JOIN tmp_ar_padron_iibb_company c
        """, (
            tag_id.id,
            from_date,
            to_date,
            uid,
            now,
            uid,
            now,
        ))

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_arba_alicuot_match_idx
            ON tmp_ar_padron_iibb_arba_alicuot
            (partner_id, tag_id, company_id, from_date, to_date)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_arba_alicuot")

        # ==========================================================
        # 9) Actualizar alícuotas existentes UNA SOLA VEZ
        # ==========================================================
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

        # ==========================================================
        # 10) Insertar alícuotas faltantes UNA SOLA VEZ
        # ==========================================================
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

        _logger.warning(
            "AFIP IIBB ARBA: fin total lineas=%s final=%s partners=%s "
            "padron_inserted=%s padron_updated=%s "
            "alicuotas_inserted=%s alicuotas_updated=%s tiempo=%.2fs",
            processed,
            total_final,
            matched_partners,
            padron_inserted,
            padron_updated,
            alicuotas_inserted,
            alicuotas_updated,
            time.monotonic() - t0,
        )

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Importación completada',
                'message': (
                    "Se importó el padrón ARBA de percepciones y retenciones.\n"
                    f"Líneas leídas: {processed}\n"
                    f"CUIT consolidados: {total_final}\n"
                    f"Partners encontrados: {matched_partners}\n"
                    f"Padrón creados: {padron_inserted}\n"
                    f"Padrón actualizados: {padron_updated}\n"
                    f"Total padrón procesado: {padron_saved}\n"
                    f"Alícuotas creadas: {alicuotas_inserted}\n"
                    f"Alícuotas actualizadas: {alicuotas_updated}"
                ),
                'type': 'success',
                'sticky': True,
                'timeout': 20000,
                'next': {'type': 'ir.actions.act_window_close'}
            }
        }

    def action_prepare_archive(self):
        """
        Botón 1.
        Guarda el ZIP/RAR, lo descomprime y guarda las rutas
        de PadronRGSPer y PadronRGSRet.
        """
        self.ensure_one()

        target_dir = self._get_download_dir()
        target_dir_real = os.path.realpath(target_dir)

        saved_path = self._save_uploaded_archive_to_dir(target_dir)
        real_data_paths = self._extract_if_needed(saved_path, target_dir)

        if isinstance(real_data_paths, str):
            kind = self._classify_padron_file(real_data_paths)

            if not kind:
                raise UserError(_(
                    "El archivo no pudo identificarse como padrón de "
                    "percepciones o retenciones.\n\n"
                    "Nombre esperado: %s o %s"
                ) % (PADRON_PER_FILENAME, PADRON_RET_FILENAME))

            real_data_paths = {
                kind: real_data_paths
            }

        if not isinstance(real_data_paths, dict):
            raise UserError(_(
                "El archivo no devolvió los padrones esperados "
                "(PadronRGSPer y PadronRGSRet)."
            ))

        if "per" not in real_data_paths:
            raise UserError(_("No se encontró el archivo de percepciones: %s") % PADRON_PER_FILENAME)

        if "ret" not in real_data_paths:
            raise UserError(_("No se encontró el archivo de retenciones: %s") % PADRON_RET_FILENAME)

        per_path = self._check_path_inside_target_dir(real_data_paths["per"], target_dir_real)
        ret_path = self._check_path_inside_target_dir(real_data_paths["ret"], target_dir_real)
        saved_path = self._check_path_inside_target_dir(saved_path, target_dir_real)

        extract_dir = os.path.dirname(per_path)

        self.write({
            'url_archive': saved_path,
            'url_per_file': per_path,
            'url_ret_file': ret_path,
            'extract_dir': extract_dir,
            'archive': False,
            'state': 'prepared',
        })

        return {
            'type': 'ir.actions.act_window',
            'name': _('Importar Alicuotas AFIP ARBA'),
            'res_model': self._name,
            'view_mode': 'form',
            'res_id': self.id,
            'target': 'new',
        }

