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
    archive = fields.Binary('Archivo a importar', required=False,
        help=("Archivo ZIP o RAR descargado desde ARBA, o TXT delimitado.\n"
              "Si se carga un ZIP/RAR, el sistema buscará dentro los archivos de percepciones y retenciones por nombre (PadronRGSPer/PadronRGSRet).")
    )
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
            
    def _get_input_paths(self):
        self.ensure_one()

        target_dir = self._get_download_dir()

        # 1) Guardar archivo subido en /opt/odoo15/afip_iibb
        saved_path = self._save_uploaded_archive_to_dir(target_dir)

        # 2) Si es ZIP/RAR, descomprimir. Si es TXT directo, devuelve el TXT.
        real_data_paths = self._extract_if_needed(saved_path, target_dir)

        # 3) Si devuelve un solo archivo, clasificarlo como per o ret
        if isinstance(real_data_paths, str):
            kind = self._classify_padron_file(real_data_paths)

            if not kind:
                raise UserError(_(
                    "El archivo subido no pudo identificarse como padrón de "
                    "percepciones o retenciones.\n\n"
                    "Nombre esperado dentro del archivo: %s o %s"
                ) % (PADRON_PER_FILENAME, PADRON_RET_FILENAME))

            real_data_paths = {
                kind: real_data_paths
            }

        # 4) Si viene de ZIP/RAR, debería devolver dict con per y ret
        if not isinstance(real_data_paths, dict):
            raise UserError(_(
                "El archivo subido no devolvió los padrones esperados "
                "(PadronRGSPer y PadronRGSRet)."
            ))

        if "per" not in real_data_paths:
            raise UserError(
                _("No se encontró el archivo de percepciones: %s")
                % PADRON_PER_FILENAME
            )

        if "ret" not in real_data_paths:
            raise UserError(
                _("No se encontró el archivo de retenciones: %s")
                % PADRON_RET_FILENAME
            )

        return real_data_paths, saved_path, target_dir
    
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

        max_bytes = int((self.max_file_mb or 350) * 1024 * 1024)
        estimated_size = int(len(self.archive) * 3 / 4)
        if estimated_size > max_bytes:
            raise UserError(
                _("El archivo supera el tamaño máximo permitido (%s MB).")
                % (self.max_file_mb or 350)
            )

        try:
            content = base64.b64decode(self.archive)
        except Exception:
            raise UserError(_("No se pudo leer el archivo subido."))

        if len(content) > max_bytes:
            raise UserError(
                _("El archivo supera el tamaño máximo permitido (%s MB).")
                % (self.max_file_mb or 350)
            )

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
            _logger.info(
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
            raise UserError(_("No se encontró el tag 'Ret/Perc IIBB ARBA'. Crealo primero en Contabilidad > Configuración > Etiquetas."))

        from_date       = date(y, m, 1)
        to_date         = date(y, m, monthrange(y, m)[1])
        period_value    = f"{m:02d}-{y:04d}"
        t0              = time.monotonic()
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

        # 2) Parse de ambos archivos
        delim = self.delimiter or ';'
        cuit_i = int(self.cuit_index)
        per_ret_i = int(self.per_ret_index)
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
        self.ensure_one()

        now = fields.Datetime.now()
        uid = self.env.uid
        cr = self.env.cr

        if self.year < 2000 or self.year > 2100:
            raise UserError(_("El año ingresado no es válido."))

        _logger.warning(
            "IMPORTANDO PADRON ARBA - SOLO PRUEBAS - NO ACTUALIZA ALÍCUOTAS EN CONTACTOS"
        )

        m = int(self.month)
        y = int(self.year)
        period_value = f"{m:02d}-{y:04d}"
        t0 = time.monotonic()

        real_data_paths, saved_path, target_dir = self._get_input_paths()

        delim = self.delimiter or ';'
        cuit_i = int(self.cuit_index)
        per_ret_i = int(self.per_ret_index)
        max_idx = max(cuit_i, per_ret_i)

        processed = 0
        inserted_rows_tmp = 0
        batch_size = 50000

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_stage")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_stage (
                partner_name text,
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
                    partner_name,
                    cuit,
                    period,
                    perception_arba,
                    retention_arba
                )
                VALUES %s
            """, rows, page_size=10000)

            return len(rows)

        for kind, file_path in [
            ("per", real_data_paths["per"]),
            ("ret", real_data_paths["ret"]),
        ]:
            batch = []

            _logger.warning(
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

                    value = self._to_float(parts[per_ret_i])

                    if kind == "per":
                        batch.append((
                            '',
                            cuit,
                            period_value,
                            value,
                            None,
                        ))
                    else:
                        batch.append((
                            '',
                            cuit,
                            period_value,
                            None,
                            value,
                        ))

                    if len(batch) >= batch_size:
                        inserted_rows_tmp += flush_stage(batch)
                        batch = []
            if batch:
                inserted_rows_tmp += flush_stage(batch)

        cr.execute("""
            CREATE INDEX tmp_ar_padron_iibb_stage_idx
            ON tmp_ar_padron_iibb_stage (cuit, period)
        """)
        cr.execute("ANALYZE tmp_ar_padron_iibb_stage")

        cr.execute("DROP TABLE IF EXISTS tmp_ar_padron_iibb_final")
        cr.execute("""
            CREATE TEMP TABLE tmp_ar_padron_iibb_final AS
            SELECT
                COALESCE(NULLIF(MAX(partner_name), ''), '') AS partner_name,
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

        cr.execute("""
            SELECT COUNT(*)
            FROM tmp_ar_padron_iibb_stage
        """)
        total_stage = cr.fetchone()[0] or 0

        cr.execute("""
            SELECT COUNT(*)
            FROM tmp_ar_padron_iibb_final
        """)
        total_final = cr.fetchone()[0] or 0

        skipped_zero = total_stage - total_final

        # UPDATE existentes
        cr.execute("""
            UPDATE ar_padron_iibb t
            SET
                partner_name = CASE
                    WHEN COALESCE(s.partner_name, '') <> ''
                    THEN s.partner_name
                    ELSE t.partner_name
                END,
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

        # INSERT faltantes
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
        
        #actualizar todos como TRUE
        cr.execute("""
            UPDATE ar_padron_iibb
            SET
                arba_verified = TRUE,
                write_uid = %s,
                write_date = %s
            WHERE period = %s
            AND arba_verified IS DISTINCT FROM TRUE
        """, (uid, now, period_value))
        padron_marked_verified = cr.rowcount

        _logger.warning(
            "AFIP IIBB ARBA: fin lineas=%s stage=%s final=%s omitidos_0_0=%s inserted=%s updated=%s marcado_como_verificado=%s tiempo=%.2fs",
            processed,
            total_stage,
            total_final,
            skipped_zero,
            padron_inserted,
            padron_updated,
            padron_marked_verified,
            time.monotonic() - t0,
        )
        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': {
                'title': 'Importación completada',
                'message': (
                    "Se actualizaron las alícuotas ARBA en contactos.\n"
                    f"Padrón marcados como verificados: {padron_marked_verified}\n"
                    f"Padrón creados: {padron_inserted}\n"
                    f"Padrón actualizados: {padron_updated}\n"
                    f"Omitidos por percepción 0 y retención 0: {skipped_zero}\n"
                ),
                'type': 'success',
                'sticky': True,
                'timeout': 20000,
                'next': {'type': 'ir.actions.act_window_close'}
            }
        }
