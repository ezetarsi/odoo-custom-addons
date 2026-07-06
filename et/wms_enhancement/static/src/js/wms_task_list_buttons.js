odoo.define('wms_enhancement.wms_task_list_buttons', function (require) {
    "use strict";

    var ListController = require('web.ListController');
    var core = require('web.core');

    var _t = core._t;

    ListController.include({
        events: _.extend({}, ListController.prototype.events, {
            'click .o_wms_task_remito_consolidado': '_onWmsTaskRemitoConsolidado',
            'click .o_wms_task_factura_consolidada': '_onWmsTaskFacturaConsolidada',
            'click .o_wms_task_send_receive_digip': '_onWmsTaskSendReceiveDigip',
        }),

        renderButtons: function ($node) {
            this._super.apply(this, arguments);
            this._wmsUpdateSelectedButtons();
        },

        _onSelectionChanged: function () {
            this._super.apply(this, arguments);
            this._wmsUpdateSelectedButtons();
        },

        _wmsUpdateSelectedButtons: function () {
            if (!this.$buttons || this.modelName !== 'wms.task') {
                return;
            }

            var selectedIds = this.getSelectedIds();
            var hasSelection = selectedIds && selectedIds.length > 0;

            this.$buttons
                .find('.o_wms_task_selected_button')
                .toggleClass('d-none', !hasSelection);
        },

        _wmsGetSelectedTaskIds: function () {
            if (this.modelName !== 'wms.task') {
                return [];
            }

            var selectedIds = this.getSelectedIds();

            if (!selectedIds.length) {
                this.do_warn(
                    _t('Tareas WMS'),
                    _t('Debe seleccionar al menos una tarea.')
                );
                return [];
            }

            return selectedIds;
        },

        _onWmsTaskRemitoConsolidado: function (ev) {
            ev.preventDefault();
            ev.stopPropagation();

            var self = this;
            var selectedIds = this._wmsGetSelectedTaskIds();

            if (!selectedIds.length) {
                return;
            }

            return this._rpc({
                model: 'wms.task',
                method: 'action_print_consolidated_remito_selected_tasks',
                args: [selectedIds],
            }).then(function (action) {
                if (action) {
                    return self.do_action(action);
                }
            });
        },

        _onWmsTaskFacturaConsolidada: function (ev) {
            ev.preventDefault();
            ev.stopPropagation();

            var self = this;
            var selectedIds = this._wmsGetSelectedTaskIds();

            if (!selectedIds.length) {
                return;
            }

            return this._rpc({
                model: 'wms.task',
                method: 'action_create_invoice_from_selected_tasks',
                args: [selectedIds],
            }).then(function (action) {
                if (action) {
                    return self.do_action(action);
                }
            });
        },

        _onWmsTaskSendReceiveDigip: function (ev) {
            ev.preventDefault();
            ev.stopPropagation();

            var self = this;
            var selectedIds = this._wmsGetSelectedTaskIds();

            if (!selectedIds.length) {
                return;
            }

            return this._rpc({
                model: 'wms.task',
                method: 'send_and_receive_digip',
                args: [selectedIds],
            }).then(function (action) {
                if (action) {
                    return self.do_action(action);
                }
            });
        },
    });

});