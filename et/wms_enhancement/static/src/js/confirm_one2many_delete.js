odoo.define('wms_enhancement.confirm_one2many_delete', function (require) {
    "use strict";

    const ListRenderer = require('web.ListRenderer');
    const Dialog = require('web.Dialog');
    const core = require('web.core');
    const _t = core._t;

    ListRenderer.include({
        _onRemoveIconClick: function (event) {
            // Aplicar solo a tu modelo de línea.
            // Cambiá 'wms.task.line' por el modelo real si es otro.
            if (this.state && this.state.model === 'wms.task.line') {
                event.stopPropagation();
                event.preventDefault();

                const self = this;
                const $row = $(event.target).closest('tr');
                const id = $row.data('id');

                Dialog.confirm(this, _t("¿Deseás eliminar esta línea de tarea?"), {
                    confirm_callback: function () {
                        if ($row.hasClass('o_selected_row')) {
                            self.trigger_up('list_record_remove', { id: id });
                        } else {
                            self.unselectRow().then(function () {
                                self.trigger_up('list_record_remove', { id: id });
                            });
                        }
                    },
                });

                return;
            }

            return this._super.apply(this, arguments);
        },
    });
});