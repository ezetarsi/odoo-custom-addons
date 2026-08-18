odoo.define('it_inside_enhancement.dashboard', function (require) {
"use strict";

/**
 * Panel «Mi trabajo»: matriz de mis tickets por prioridad, mi desempeño
 * contra el objetivo, y una tarjeta por equipo.
 *
 * Las cifras las calcula it.ticket.get_dashboard_data() en Python; acá solo
 * se pintan y se traducen los clicks a dominios. Si algo falla se traga el
 * error y queda el kanban normal: un panel roto no puede dejar al técnico
 * sin tablero.
 */

var KanbanController = require('web.KanbanController');
var KanbanView = require('web.KanbanView');
var viewRegistry = require('web.view_registry');
var core = require('web.core');

var QWeb = core.qweb;

var PRIORITY_BY_BUCKET = {
    high: '2',
    urgent: '3',
};

var ItDashboardController = KanbanController.extend({
    events: _.extend({}, KanbanController.prototype.events, {
        'click .o_it_click[data-bucket]': '_onMyCellClicked',
        'click .o_it_click[data-team]': '_onTeamStatClicked',
        'click .o_it_team_open': '_onTeamStatClicked',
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
                    'it_inside_enhancement.Dashboard', { data: data }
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
     * Una celda de «Mis tickets»: mis abiertos, acotados por prioridad y,
     * si se clickeó la fila de SLA, por incumplidos.
     */
    _onMyCellClicked: function (event) {
        var $cell = $(event.currentTarget);
        var domain = [
            ['assigned_user_id', '=', this.getSession().uid],
            ['is_closed', '=', false],
        ];

        var priority = PRIORITY_BY_BUCKET[$cell.data('bucket')];
        if (priority) {
            domain.push(['priority', '=', priority]);
        }

        if ($cell.data('metric') === 'breached') {
            domain.push(['sla_status', '=', 'breached']);
        }

        this.update({ domain: domain }, { reload: true });
    },

    /**
     * Un contador de la tarjeta de equipo.
     */
    _onTeamStatClicked: function (event) {
        var $stat = $(event.currentTarget);
        var domain = [
            ['team_id', '=', $stat.data('team')],
            ['is_closed', '=', false],
        ];

        switch ($stat.data('metric')) {
            case 'unassigned':
                domain.push(['assigned_user_id', '=', false]);
                break;
            case 'urgent':
                domain.push(['priority', '=', '3']);
                break;
            case 'breached':
                domain.push(['sla_status', '=', 'breached']);
                break;
        }

        this.update({ domain: domain }, { reload: true });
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
