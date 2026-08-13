odoo.define('it_inside_enhancement.dashboard', function (require) {
"use strict";

/**
 * Recuadros de resumen encima del tablero de «Mi trabajo».
 *
 * Las cifras las calcula Python en it.ticket.get_dashboard_data(); acá solo
 * se pintan. Si algo falla, se traga el error y queda el kanban normal: un
 * panel roto no puede dejar al técnico sin tablero.
 */

var KanbanController = require('web.KanbanController');
var KanbanView = require('web.KanbanView');
var viewRegistry = require('web.view_registry');
var core = require('web.core');

var QWeb = core.qweb;

var ItDashboardController = KanbanController.extend({
    events: _.extend({}, KanbanController.prototype.events, {
        'click .o_it_tile[data-filter]': '_onTileClicked',
    }),

    /**
     * @override
     */
    start: function () {
        var self = this;
        return this._super.apply(this, arguments).then(function () {
            self.$dashboard = $('<div class="o_it_dashboard"/>');
            self.$('.o_kanban_view').before(self.$dashboard);
            return self._refreshDashboard();
        });
    },

    /**
     * @override
     */
    update: function () {
        var self = this;
        return this._super.apply(this, arguments).then(function () {
            return self._refreshDashboard();
        });
    },

    //----------------------------------------------------------------------
    // Private
    //----------------------------------------------------------------------

    _refreshDashboard: function () {
        var self = this;

        if (!this.$dashboard) {
            return Promise.resolve();
        }

        return this._rpc({
            model: 'it.ticket',
            method: 'get_dashboard_data',
            args: [],
        }).then(function (data) {
            try {
                self.$dashboard.html(QWeb.render(
                    'it_inside_enhancement.Dashboard', { values: data }
                ));
            } catch (error) {
                self.$dashboard.empty();
                console.warn('No se pudo pintar el panel de IT:', error);
            }
        }).guardedCatch(function (error) {
            self.$dashboard.empty();
            console.warn('No se pudieron traer las cifras del panel:', error);
        });
    },

    /**
     * Cada recuadro es un atajo: click aplica el filtro correspondiente.
     */
    _onTileClicked: function (event) {
        var filter = $(event.currentTarget).data('filter');

        if (!filter) {
            return;
        }

        this.update({ domain: this._domainForFilter(filter) }, { reload: true });
    },

    _domainForFilter: function (filter) {
        var uid = this.getSession().uid;
        var mine = [['assigned_user_id', '=', uid], ['is_closed', '=', false]];

        switch (filter) {
            case 'breached':
                return mine.concat([['sla_status', '=', 'breached']]);
            case 'blocked':
                return mine.concat([['kanban_state', '=', 'blocked']]);
            case 'unassigned':
                return [['assigned_user_id', '=', false], ['is_closed', '=', false]];
            default:
                return mine;
        }
    },
});

var ItDashboardView = KanbanView.extend({
    config: _.extend({}, KanbanView.prototype.config, {
        Controller: ItDashboardController,
    }),
});

viewRegistry.add('it_dashboard', ItDashboardView);

return {
    Controller: ItDashboardController,
    View: ItDashboardView,
};

});
