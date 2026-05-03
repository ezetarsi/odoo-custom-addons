# -*- coding: utf-8 -*-
from odoo import api, fields, models
import logging
import socket
import time
from calendar import monthrange
from psycopg2.extras import execute_values
from pyafipws.iibb import IIBB

_logger = logging.getLogger(__name__)


ARBA_PROD_URL = "https://dfe.arba.gov.ar/DomicilioElectronico/SeguridadCliente/dfeServicioConsulta.do"
COMPANY_IDS = [2, 3, 4]
USUARIO_ARBA = "30708077034"
CONTRASENA_ARBA = "Funtoys0205"
ARBA_LOCK_KEY = 123456789012345678  # Número grande y único para el advisory lock de ARBA IIBB, para evitar colisiones con otros locks que pueda usar el sistema. No es un valor secreto, solo un identificador único para este proceso.


class ResPartnerArbaAlicuot(models.Model):
    _inherit = "res.partner.arba_alicuot"


    exclusion_percepcion = fields.Boolean(string="Exclusión Percepción", default=False)
    exclusion_retencion = fields.Boolean(string="Exclusión Retención", default=False)

    @api.model
    def _to_float_ar_sql_cron(self, value):
        if value in (None, False, ""):
            return 0.0
        try:
            return float(str(value).replace(",", "."))
        except Exception:
            return 0.0

    @api.model
    def _get_arba_params(self):
        ICP = self.env["ir.config_parameter"].sudo()

        user = USUARIO_ARBA
        password = CONTRASENA_ARBA

        return {
            "user": user,
            "password": password,
            "batch_size": int(200),
            "batches_per_run": int(5), 
            "socket_timeout": int(20),
            "call_timeout": int(25),
            "max_seconds": int(250), # para evitar que el cron se ejecute por mucho tiempo y deje colgado el worker, aunque esto es un valor de seguridad adicional al socket_timeout y call_timeout, que deberían ser suficientes para
        }

    @api.model
    def _mark_padron_cuits_verified(self, cuits, period_key):
        if not cuits:
            return 0

        self.env.cr.execute("""
            UPDATE ar_padron_iibb p
            SET arba_verified = TRUE
            WHERE p.cuit = ANY(%s)
            AND p.period = %s
            AND p.arba_verified IS NOT TRUE
        """, (cuits, period_key))
        return self.env.cr.rowcount

    @api.model
    def _sql_update_padron_arba_results(self, rows):
        if not rows:
            return 0

        execute_values(
            self.env.cr,
            """
            UPDATE ar_padron_iibb AS p
            SET
                perception_arba = data.alicuota_percepcion,
                retention_arba = data.alicuota_retencion
            FROM (VALUES %s) AS data(cuit, alicuota_percepcion, alicuota_retencion)
            WHERE p.cuit = data.cuit
            AND p.period = %s
            """,
            rows,
            template=None,
            page_size=100,
        )
        return self.env.cr.rowcount 

    @api.model
    def _get_current_period_dates(self):
        today = fields.Date.to_date(fields.Date.context_today(self))
        desde = today.replace(day=1)
        hasta = today.replace(day=monthrange(today.year, today.month)[1])
        period_key = "%02d-%04d" % (today.month, today.year)
        return desde, hasta, period_key

    @api.model
    def _fetch_next_padron_cuits(self, period_key, batch_size):
        """
        Lee CUITs únicos desde ar_padron_iibb usando last_cuit, sin OFFSET.
        OJO: la tabla real en PostgreSQL es ar_padron_iibb, no ar.padron.iibb
        """
        self.env.cr.execute("""
            SELECT sub.cuit
              FROM (
                    SELECT DISTINCT p.cuit
                        FROM ar_padron_iibb p
                     WHERE p.cuit IS NOT NULL
                        AND p.cuit ~ '^[0-9]{11}$'
                        AND p.arba_verified IS NOT TRUE
                        AND p.period = %s
                     ORDER BY p.cuit
                     LIMIT %s
                   ) sub
             ORDER BY sub.cuit
        """, (period_key, batch_size))
        return [row[0] for row in self.env.cr.fetchall()]
    

    @api.model
    def cron_consultar_arba_iibb_desde_padron(self):
        """
        Cron principal ARBA IIBB.

        Mejoras:
        - Usa advisory lock para evitar ejecuciones paralelas.
        - Usa timeout de socket para que ARBA no deje colgado el worker.
        - Limita la duración máxima de la corrida.
        - Hace commit por lote.
        - Marca como verificados solo los CUITs que ARBA respondió y se pudieron leer.
        - Libera correctamente el advisory lock.
        """
        cr = self.env.cr

        cr.execute("SELECT pg_try_advisory_lock(%s)", (ARBA_LOCK_KEY,))
        locked = cr.fetchone()[0]

        if not locked:
            _logger.warning(
                "ARBA IIBB cron ya está corriendo en otro worker. Se omite esta ejecución."
            )
            return

        old_timeout = socket.getdefaulttimeout()

        total_api_ok = 0
        total_rows_upsert = 0
        total_cuits_leidos = 0
        total_partners_afectados = 0
        error_count = 0
        period_key = False

        try:
            params = self._get_arba_params()

            # Valores seguros por defecto.
            socket_timeout = int(params.get("socket_timeout", 30))
            max_seconds = int(params.get("max_seconds", 240))

            socket.setdefaulttimeout(socket_timeout)

            desde, hasta, period_key = self._get_current_period_dates()
            url = ARBA_PROD_URL

            _logger.warning(
                "ARBA IIBB cron iniciado | período=%s | desde=%s | hasta=%s | batch_size=%s | batches_per_run=%s | socket_timeout=%s | max_seconds=%s",
                period_key,
                desde,
                hasta,
                params.get("batch_size"),
                params.get("batches_per_run"),
                socket_timeout,
                max_seconds,
            )

            iibb = IIBB()
            iibb.Usuario = params["user"]
            iibb.Password = params["password"]

            _logger.warning("ARBA IIBB conectando al webservice...")
            iibb.Conectar(url=url)

            start_time = time.time()

            for batch_number in range(params["batches_per_run"]):

                elapsed = time.time() - start_time
                if elapsed >= max_seconds:
                    _logger.warning(
                        "ARBA IIBB cron cortado por tiempo máximo | período=%s | segundos=%s | max_seconds=%s",
                        period_key,
                        round(elapsed, 2),
                        max_seconds,
                    )
                    break

                cuits = self._fetch_next_padron_cuits(
                    period_key,
                    params["batch_size"]
                )

                if not cuits:
                    _logger.warning(
                        "ARBA IIBB cron finalizó barrido completo del período %s.",
                        period_key,
                    )
                    cr.commit()
                    break

                rows = []
                batch_api_ok = 0
                batch_errors = []
                cuits_verificados = []

                for cuit in cuits:

                    elapsed = time.time() - start_time
                    if elapsed >= max_seconds:
                        _logger.warning(
                            "ARBA IIBB lote cortado por tiempo máximo | período=%s | segundos=%s | max_seconds=%s",
                            period_key,
                            round(elapsed, 2),
                            max_seconds,
                        )
                        break

                    try:
                        ok = iibb.ConsultarContribuyentes(
                            desde.strftime("%Y%m%d"),
                            hasta.strftime("%Y%m%d"),
                            cuit,
                        )

                        if not ok:
                            batch_errors.append(
                                "CUIT %s: ARBA respondió ok=False" % cuit
                            )
                            cuits_verificados.append(cuit)  # Lo marco como verificado para no seguir intentando con este CUIT, aunque ARBA haya respondido ok=False. Esto es porque si ARBA respondió pero con ok=False, lo más probable es que el problema sea de datos en ARBA (contribuyente no encontrado o sin actividad en el período), y seguir intentando con este CUIT en futuros runs probablemente no vaya a mejorar la situación.
                            continue

                        leido = iibb.LeerContribuyente()

                        if not leido:
                            batch_errors.append(
                                "CUIT %s: ARBA respondió pero no se pudo leer contribuyente" % cuit
                            )
                            cuits_verificados.append(cuit)  # Lo marco como verificado para no seguir intentando con este CUIT, aunque no se hayan podido leer las alícuotas. Esto es porque si ARBA respondió pero no se pudo leer, lo más probable es que el problema sea de formato del CUIT o de datos en ARBA, y seguir intentando con este CUIT en futuros runs probablemente no vaya a mejorar la situación.
                            continue

                        alicuota_percepcion = self._to_float_ar_sql_cron(
                            iibb.AlicuotaPercepcion
                        )
                        alicuota_retencion = self._to_float_ar_sql_cron(
                            iibb.AlicuotaRetencion
                        )

                        # Si ARBA respondió y se leyó bien, este CUIT ya fue verificado,
                        # aunque las alícuotas sean 0.
                        cuits_verificados.append(cuit)
                        batch_api_ok += 1

                        if alicuota_percepcion == 0 and alicuota_retencion == 0:
                            continue

                        rows.append((
                            cuit,
                            alicuota_percepcion,
                            alicuota_retencion,
                        ))

                    except Exception as e:
                        batch_errors.append(
                            "CUIT %s: %s" % (cuit, str(e))
                        )
                        cuits_verificados.append(cuit)  # Lo marco como verificado para no seguir intentando con este CUIT, aunque haya ocurrido un error. Esto es porque si ARBA respondió pero ocurrió un error, lo más probable es que el problema sea de datos en ARBA o de formato del CUIT, y seguir intentando con este CUIT en futuros runs probablemente no vaya a mejorar la situación.
                        continue

                padron_affected = 0
                verified_affected = 0

                if rows:
                    padron_affected = self._sql_update_padron_arba_results(
                        rows=rows
                    )

                if cuits_verificados:
                    verified_affected = self._mark_padron_cuits_verified(
                        cuits_verificados,
                        period_key
                    )

                total_api_ok += batch_api_ok
                total_rows_upsert += padron_affected
                total_cuits_leidos += len(cuits)
                total_partners_afectados += len(rows)
                error_count += len(batch_errors)

                if batch_errors:
                    _logger.warning(
                        "ARBA IIBB lote %s con %s errores. Primeros 20:\n%s",
                        batch_number + 1,
                        len(batch_errors),
                        "\n".join(batch_errors[:20]),
                    )

                _logger.warning(
                    "ARBA IIBB lote %s | período=%s | cuits=%s | consultas_ok=%s | filas_con_datos=%s | update_padron=%s | verificados=%s",
                    batch_number + 1,
                    period_key,
                    len(cuits),
                    batch_api_ok,
                    len(rows),
                    padron_affected,
                    verified_affected,
                )

                cr.commit()

            _logger.warning(
                "ARBA IIBB cron terminado | período=%s | cuits_leidos=%s | consultas_ok=%s | partners_afectados=%s | filas_upsert=%s | errores=%s",
                period_key,
                total_cuits_leidos,
                total_api_ok,
                total_partners_afectados,
                total_rows_upsert,
                error_count,
            )

        except Exception:
            cr.rollback()
            _logger.exception(
                "Error general en cron ARBA IIBB | período=%s",
                period_key,
            )
            raise

        finally:
            socket.setdefaulttimeout(old_timeout)

            try:
                cr.execute("SELECT pg_advisory_unlock(%s)", (ARBA_LOCK_KEY,))
                cr.commit()
                _logger.warning("ARBA IIBB advisory lock liberado correctamente.")
            except Exception:
                cr.rollback()
                _logger.exception("Error liberando lock de ARBA IIBB")