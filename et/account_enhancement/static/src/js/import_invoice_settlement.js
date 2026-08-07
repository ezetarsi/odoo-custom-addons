/** @odoo-module **/

import { registry } from "@web/core/registry";

/**
 * Descarga el PDF de la liquidación y sigue con la acción de params.next.
 *
 * Odoo encadena una sola acción con "next". Una ir.actions.act_url de
 * descarga corta la cadena, así que al bajar el PDF se dejaba de abrir
 * la factura. Acá la descarga se dispara con un <a download>, que no
 * navega ni consume la acción, y después se devuelve la acción
 * siguiente: el action_service la ejecuta igual que hace
 * display_notification con su propio "next".
 */
registry.category("actions").add(
    "settlement_download_and_open",
    (env, action) => {
        const params = (action && action.params) || {};

        if (params.url) {
            try {
                const link = document.createElement("a");
                link.href = params.url;
                // El servidor responde con Content-Disposition: attachment,
                // así que el nombre lo pone el adjunto.
                link.setAttribute("download", "");
                link.style.display = "none";
                document.body.appendChild(link);
                link.click();
                link.remove();
            } catch (error) {
                // Que falle la descarga no debe impedir abrir la factura.
                console.error(
                    "No se pudo descargar la liquidación importada",
                    error
                );
            }
        }

        return params.next || { type: "ir.actions.act_window_close" };
    }
);
