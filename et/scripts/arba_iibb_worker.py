# -*- coding: utf-8 -*-
import os
import time
import socket
import requests
from datetime import date
from calendar import monthrange

from pyafipws.iibb import IIBB

ODOO_URL = os.getenv("ODOO_URL", "https://one.sebigus.com.ar")
ODOO_DB = os.getenv("ODOO_DB", "one")
ODOO_USER = os.getenv("ODOO_USER", "robert.maldonado@sebigus.com.ar")
ODOO_PASSWORD = os.getenv("ODOO_PASSWORD", "tito123")

ARBA_PROD_URL = "https://dfe.arba.gov.ar/DomicilioElectronico/SeguridadCliente/dfeServicioConsulta.do"
ARBA_USER = os.getenv("ARBA_USER", "30708077034")
ARBA_PASSWORD = os.getenv("ARBA_PASSWORD", "Funtoys0205")

PERIOD = os.getenv("ARBA_PERIOD", "")
BATCH_SIZE = int(os.getenv("ARBA_BATCH_SIZE", "100"))
MAX_BATCHES = int(os.getenv("ARBA_MAX_BATCHES", "10"))
SOCKET_TIMEOUT = int(os.getenv("ARBA_SOCKET_TIMEOUT", "25"))


def get_period():
    if PERIOD:
        return PERIOD

    today = date.today()
    return "%02d-%04d" % (today.month, today.year)


def get_dates_from_period(period):
    month, year = period.split("-")
    month = int(month)
    year = int(year)
    
    print("Calculando fechas desde período %s..." % period)
    print("Mes:", month)
    print("Año:", year)
    print("Primer día del mes:", date(year, month, 1))
    print("Último día del mes:", date(year, month, monthrange(year, month)[1]))

    desde = date(year, month, 1)
    hasta = desde.replace(day=monthrange(year, month)[1])
    return desde, hasta


def to_float_ar(value):
    if value in (None, False, ""):
        return 0.0

    value = str(value).strip()

    if "," in value and "." in value:
        value = value.replace(".", "").replace(",", ".")
    elif "," in value:
        value = value.replace(",", ".")

    try:
        return float(value)
    except Exception:
        return 0.0


def odoo_jsonrpc(url, service, method, args):
    payload = {
        "jsonrpc": "2.0",
        "method": "call",
        "params": {
            "service": service,
            "method": method,
            "args": args,
        },
        "id": int(time.time() * 1000),
    }

    response = requests.post(
        "%s/jsonrpc" % url.rstrip("/"),
        json=payload,
        timeout=60,
    )

    response.raise_for_status()
    data = response.json()

    if data.get("error"):
        raise Exception(data["error"])

    return data.get("result")


def connect_odoo():
    uid = odoo_jsonrpc(
        ODOO_URL,
        "common",
        "login",
        [ODOO_DB, ODOO_USER, ODOO_PASSWORD],
    )

    if not uid:
        raise Exception("No se pudo autenticar contra Odoo.")

    return uid


def odoo_execute(uid, model, method, args):
    return odoo_jsonrpc(
        ODOO_URL,
        "object",
        "execute_kw",
        [
            ODOO_DB,
            uid,
            ODOO_PASSWORD,
            model,
            method,
            args,
        ],
    )


def dump_iibb_debug(iibb):
    print("---- DEBUG ARBA ----")

    attrs = [
        "Excepcion",
        "ErrMsg",
        "Error",
        "Mensaje",
        "Observaciones",
        "Resultado",
        "XmlRequest",
        "XmlResponse",
        "Traceback",
    ]

    for attr in attrs:
        try:
            value = getattr(iibb, attr, None)
            if value:
                print("%s: %s" % (attr, value))
        except Exception:
            pass

    print("--------------------")

def consultar_arba(iibb, cuit, desde, hasta):
    ok = iibb.ConsultarContribuyentes(
        desde.strftime("%Y%m%d"),
        hasta.strftime("%Y%m%d"),
        cuit,
    )

    print("ARBA ConsultarContribuyentes | CUIT: %s | OK: %s" % (cuit, ok))

    if not ok:
        dump_iibb_debug(iibb)
        return None

    leido = iibb.LeerContribuyente()

    print("ARBA LeerContribuyente | CUIT: %s | LEIDO: %s" % (cuit, leido))

    if not leido:
        dump_iibb_debug(iibb)
        return None

    perception_arba = to_float_ar(iibb.AlicuotaPercepcion)
    retention_arba = to_float_ar(iibb.AlicuotaRetencion)

    print(
        "ARBA Resultado | CUIT=%s | Percepcion=%s | Retencion=%s"
        % (cuit, perception_arba, retention_arba)
    )

    return {
        "cuit": cuit,
        "perception_arba": perception_arba,
        "retention_arba": retention_arba,
    }


def main():
    socket.setdefaulttimeout(SOCKET_TIMEOUT)

    if not ODOO_PASSWORD:
        raise Exception("Falta ODOO_PASSWORD.")
    if not ARBA_USER or not ARBA_PASSWORD:
        raise Exception("Falta ARBA_USER o ARBA_PASSWORD.")

    period = get_period()
    desde, hasta = get_dates_from_period(period)

    print("Conectando a Odoo...")
    uid = connect_odoo()

    print("Conectando a ARBA...")
    iibb = IIBB()
    iibb.Usuario = ARBA_USER
    iibb.Password = ARBA_PASSWORD
    iibb.Conectar(url=ARBA_PROD_URL)
    print("Conectado a ARBA. Versión del servicio:", iibb.Version)

    total_consultados = 0
    total_enviados = 0
    total_errores = 0

    for batch_number in range(1, MAX_BATCHES + 1):
        cuits = odoo_execute(
            uid,
            "res.partner.arba_alicuot",
            "external_get_arba_pending_cuits",
            [period, BATCH_SIZE],
        )

        if not cuits:
            print("No quedan CUITs pendientes para período %s." % period)
            break

        print("Lote %s | CUITs recibidos desde Odoo: %s" % (
            batch_number,
            len(cuits),
        ))

        rows_ok = []
        errores = []
        
        for cuit in cuits:
            try:
                print("Consultando ARBA para CUIT %s..." % cuit)
                print("Fechas de consulta: Desde %s Hasta %s" % (desde, hasta))
                row = consultar_arba(iibb, cuit, desde, hasta)
                total_consultados += 1

                if not row:
                    errores.append("CUIT %s: ARBA devolvió False o no se pudo leer." % cuit)
                    total_errores += 1
                    continue

                rows_ok.append(row)

                print(
                    "OK %s | Perc=%s | Ret=%s" % (
                        cuit,
                        row["perception_arba"],
                        row["retention_arba"],
                    )
                )

            except Exception as e:
                errores.append("CUIT %s: %s" % (cuit, str(e)))
                total_errores += 1
                print("ERROR %s: %s" % (cuit, str(e)))

        if rows_ok:
            result = odoo_execute(
                uid,
                "res.partner.arba_alicuot",
                "external_register_arba_batch",
                [period, rows_ok],
            )

            total_enviados += len(rows_ok)

            print("Resultado Odoo:")
            print(result)

        if errores:
            print("Errores del lote:")
            for err in errores[:20]:
                print(err)

        time.sleep(1)

    print("FIN")
    print("Consultados ARBA:", total_consultados)
    print("Enviados a Odoo:", total_enviados)
    print("Errores:", total_errores)


if __name__ == "__main__":
    main()