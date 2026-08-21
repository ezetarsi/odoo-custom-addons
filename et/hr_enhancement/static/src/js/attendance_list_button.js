odoo.define('hr_enhancement.tree_button', function (require) {
    "use strict";

    var ListController = require('web.ListController');
    var ListView = require('web.ListView');
    var viewRegistry = require('web.view_registry');

    /**
     * Alta de asistencias desde un modal, en la vista lista.
     *
     * La lista es `editable="bottom"`, así que el botón Crear de Odoo
     * agregaba una fila vacía al final: en una lista larga el supervisor
     * tenía que bajar hasta el fondo para cargar, y la fila nueva quedaba
     * entre registros de otra fecha. Acá el Crear abre el asistente.
     *
     * El kanban no necesita este parche: resuelve lo mismo con el atributo
     * `on_create` de la vista, que es nativo de Odoo.
     */
    var AttendanceListController = ListController.extend({

        /**
         * @override
         * Desvía el Crear nativo al asistente en vez de abrir una fila.
         */
        _onCreateRecord: function (ev) {
            if (this._isAttendanceList()) {
                if (ev && ev.stopPropagation) {
                    ev.stopPropagation();
                }

                this._openAttendanceWizard();
                return;
            }

            return this._super.apply(this, arguments);
        },

        _isAttendanceList: function () {
            var state = (
                this.model && this.model.get
                    ? this.model.get(this.handle, {raw: true})
                    : {}
            ) || {};

            return (state.model || this.modelName) === 'hr.attendance';
        },

        /**
         * Abre el asistente y recarga la lista al cerrarlo, para que el
         * registro recién cargado se vea sin refrescar a mano.
         */
        _openAttendanceWizard: function () {
            var self = this;

            this.do_action('hr_enhancement.action_hr_attendance_create_wizard', {
                on_close: function () {
                    self.reload();
                },
            });
        },
    });

    var AttendanceListView = ListView.extend({
        config: _.extend({}, ListView.prototype.config, {
            Controller: AttendanceListController,
        }),
    });

    viewRegistry.add('o_hr_attendance_eventual_tree', AttendanceListView);

    return AttendanceListView;
});
