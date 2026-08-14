odoo.define('it_inside_enhancement.sla_countdown', function (require) {
"use strict";

/**
 * Widget de cuenta regresiva de SLA.
 *
 * date_deadline es una fecha fija, pero lo que el técnico necesita leer es
 * cuánto falta *ahora*. Sin esto el tablero muestra un número que envejece en
 * silencio hasta que alguien recarga la página.
 *
 * Se refresca cada 30 segundos y frena solo cuando el reloj está en pausa o
 * el ticket ya se cerró, para no dejar intervalos vivos al pedo.
 */

var AbstractField = require('web.AbstractField');
var fieldRegistry = require('web.field_registry');

var REFRESH_MS = 30 * 1000;
var STATUS_CLASSES = 'o_it_sla_ok o_it_sla_risk o_it_sla_breached ' +
                     'o_it_sla_paused o_it_sla_met';

var SlaCountdown = AbstractField.extend({
    tagName: 'span',
    className: 'o_it_sla_countdown',
    supportedFieldTypes: ['datetime'],

    init: function () {
        this._super.apply(this, arguments);
        this._timer = null;
    },

    destroy: function () {
        this._stopTimer();
        this._super.apply(this, arguments);
    },

    //----------------------------------------------------------------------
    // Private
    //----------------------------------------------------------------------

    _stopTimer: function () {
        if (this._timer) {
            clearInterval(this._timer);
            this._timer = null;
        }
    },

    /**
     * sla_status tiene que estar en la vista para que llegue acá. Si no está,
     * el widget igual funciona: cae en el cálculo por fecha.
     */
    _slaStatus: function () {
        return (this.recordData && this.recordData.sla_status) || false;
    },

    /**
     * Minutos a texto corto: "45 min", "2 h 10", "3 d 4 h".
     */
    _humanize: function (minutes) {
        var total = Math.abs(minutes);

        if (total < 60) {
            return total + ' min';
        }

        var hours = Math.floor(total / 60);

        if (hours < 24) {
            var restMinutes = total % 60;
            return restMinutes ? hours + ' h ' + restMinutes : hours + ' h';
        }

        var days = Math.floor(hours / 24);
        var restHours = hours % 24;

        return restHours ? days + ' d ' + restHours + ' h' : days + ' d';
    },

    _paint: function () {
        var status = this._slaStatus();
        var minutes = this.value.diff(moment.utc(), 'minutes');
        var label;
        var klass;

        if (status === 'met') {
            label = 'cumplido';
            klass = 'o_it_sla_met';
        } else if (status === 'paused') {
            label = 'en pausa';
            klass = 'o_it_sla_paused';
        } else if (minutes < 0) {
            label = 'vencido hace ' + this._humanize(minutes);
            klass = 'o_it_sla_breached';
        } else {
            label = 'faltan ' + this._humanize(minutes);
            klass = status === 'at_risk' ? 'o_it_sla_risk' : 'o_it_sla_ok';
        }

        this.$el
            .removeClass(STATUS_CLASSES)
            .addClass(klass)
            .text(label)
            .attr('title', this.value.local().format('DD/MM/YYYY HH:mm'));
    },

    _render: function () {
        this._stopTimer();

        if (!this.value) {
            this.$el.removeClass(STATUS_CLASSES).empty().removeAttr('title');
            return;
        }

        this._paint();

        var status = this._slaStatus();
        if (status !== 'met' && status !== 'paused') {
            this._timer = setInterval(this._paint.bind(this), REFRESH_MS);
        }
    },
});

fieldRegistry.add('sla_countdown', SlaCountdown);

return SlaCountdown;

});
