from odoo import http
from odoo.http import request
from odoo.tools.pdf import merge_pdf
import logging

_logger = logging.getLogger(__name__)


class WMSTaskController(http.Controller):

    def _get_type_proportion(self, invoicing_type):
        invoicing_type = str(invoicing_type or '').strip().upper()
        proportions = {
            'TIPO 1': (1.0, 0.0),
            'TIPO 2': (0.5, 0.5),
            'TIPO 3': (0.0, 1.0),
            'TIPO 4': (0.25, 0.75),
        }
        return proportions.get(invoicing_type, (1.0, 0.0))

    @http.route('/nremito/auto/<int:task_id>', type='http', auth='user', website=False)
    def remito_auto_merged(self, task_id, **kwargs):
        task = request.env['wms.task'].browse(task_id)
        if not task.exists():
            return request.not_found()

        tipo = task.invoicing_type
        blanco_pct, negro_pct = self._get_type_proportion(tipo)

        pdf_parts = []

        # Remito A
        if blanco_pct > 0:
            company_a = task.company_id
            pdf_a = task._build_remito_pdf(task, blanco_pct, company_a, 'a')
            if pdf_a:
                pdf_parts.append(pdf_a)

        # Remito B
        if negro_pct > 0:
            company_b = request.env['res.company'].browse(1) if tipo == 'TIPO 3' else task.company_id
            pdf_b = task._build_remito_pdf(task, negro_pct, company_b, 'b')
            if pdf_b:
                pdf_parts.append(pdf_b)

        if not pdf_parts:
            return request.make_response(
                "Nada para imprimir",
                headers=[('Content-Type', 'text/plain; charset=utf-8')]
            )

        pdf_bytes = pdf_parts[0] if len(pdf_parts) == 1 else merge_pdf(pdf_parts)

        filename = 'REM_%s.pdf' % ((task.name or str(task_id)).replace('/', '-'))
        headers = [
            ('Content-Type', 'application/pdf'),
            ('Content-Length', str(len(pdf_bytes))),
            ('Content-Disposition', 'inline; filename="%s"' % filename),
            ('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0'),
            ('Pragma', 'no-cache'),
        ]
        return request.make_response(pdf_bytes, headers=headers)

    @http.route('/nremito/a/<int:task_id>', type='http', auth='user', website=False)
    def remito_a(self, task_id, **kwargs):
        task = request.env['wms.task'].browse(task_id)
        if not task.exists():
            return request.not_found()

        tipo = task.invoicing_type
        proportion, _ = self._get_type_proportion(tipo)

        if proportion == 0:
            return request.not_found()

        company_id = task.company_id
        pdf = task._build_remito_pdf(task, proportion, company_id, 'a')

        filename = 'REM_%s_A.pdf' % ((task.name or str(task_id)).replace('/', '-'))
        return request.make_response(
            pdf,
            headers=[
                ('Content-Type', 'application/pdf'),
                ('Content-Disposition', f'inline; filename="{filename}"'),
            ]
        )

    @http.route('/nremito/b/<int:task_id>', type='http', auth='user', website=False)
    def remito_b(self, task_id, **kwargs):
        task = request.env['wms.task'].browse(task_id)
        if not task.exists():
            return request.not_found()

        tipo = task.invoicing_type
        _, proportion = self._get_type_proportion(tipo)

        if proportion == 0:
            return request.not_found()

        company_id = request.env['res.company'].browse(1) if tipo == 'TIPO 3' else task.company_id
        pdf = task._build_remito_pdf(task, proportion, company_id, 'b')

        filename = 'REM_%s_B.pdf' % ((task.name or str(task_id)).replace('/', '-'))
        return request.make_response(
            pdf,
            headers=[
                ('Content-Type', 'application/pdf'),
                ('Content-Disposition', f'inline; filename="{filename}"'),
            ]
        )


    #-------------------------------------------------
    #
    #                   REMITO MERGE
    #
    #-------------------------------------------------
    @http.route('/nremito/consolidado', type='http', auth='user', website=False)
    def remito_consolidado(self, task_ids='', **kwargs):
        ids = []

        for item in str(task_ids or '').split(','):
            item = item.strip()
            if item.isdigit():
                ids.append(int(item))

        if not ids:
            return request.make_response(
                "No se seleccionaron tareas.",
                headers=[('Content-Type', 'text/plain; charset=utf-8')]
            )

        tasks = request.env['wms.task'].browse(ids).exists()

        if not tasks:
            return request.not_found()

        try:
            tasks._validate_selected_tasks_for_consolidation(require_not_invoiced=False)

            base_task = tasks[0]
            tipo = base_task.invoicing_type
            blanco_pct, negro_pct = self._get_type_proportion(tipo)

            pdf_parts = []

            # Remito A
            if blanco_pct > 0:
                company_a = base_task.company_id

                remito_a = tasks._prepare_selected_tasks_remito_data(
                    company_id=company_a,
                    proportion=blanco_pct,
                    remito_type='a',
                )

                pdf_a = tasks._build_selected_tasks_remito_pdf(remito_a)

                if pdf_a:
                    pdf_parts.append(pdf_a)

            # Remito B
            if negro_pct > 0:
                company_b = request.env['res.company'].browse(1) if tipo == 'TIPO 3' else base_task.company_id

                remito_b = tasks._prepare_selected_tasks_remito_data(
                    company_id=company_b,
                    proportion=negro_pct,
                    remito_type='b',
                )

                pdf_b = tasks._build_selected_tasks_remito_pdf(remito_b)

                if pdf_b:
                    pdf_parts.append(pdf_b)

            if not pdf_parts:
                return request.make_response(
                    "Nada para imprimir.",
                    headers=[('Content-Type', 'text/plain; charset=utf-8')]
                )

            pdf_bytes = pdf_parts[0] if len(pdf_parts) == 1 else merge_pdf(pdf_parts)

            filename = 'REM_CONSOLIDADO_%s.pdf' % "-".join(tasks.mapped('name')).replace('/', '-')

            headers = [
                ('Content-Type', 'application/pdf'),
                ('Content-Length', str(len(pdf_bytes))),
                ('Content-Disposition', 'inline; filename="%s"' % filename[:180]),
                ('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0'),
                ('Pragma', 'no-cache'),
            ]

            return request.make_response(pdf_bytes, headers=headers)

        except Exception as e:
            _logger.exception("Error generando remito consolidado")

            return request.make_response(
                str(e),
                headers=[('Content-Type', 'text/plain; charset=utf-8')]
            )