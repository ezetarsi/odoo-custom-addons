odoo.define('hr_enhancement.hour_picker', function (require) {
    "use strict";

    var AbstractField = require('web.AbstractField');
    var fieldRegistry = require('web.field_registry');

    /**
     * Selector de hora del reloj para campos Float.
     *
     * Odoo no trae un selector de hora: para horarios usa `float_time`, que
     * es una caja de texto donde hay que escribir "15:30" a mano. Para una
     * duración está bien, pero para "a qué hora se va" es incómodo y se
     * presta a cargar cualquier cosa.
     *
     * Este widget renderiza un <input type="time">, que en el navegador
     * abre el reloj nativo -y en el celular, el selector del sistema-. El
     * valor sigue guardándose como Float, así que ningún cálculo cambia.
     *
     * El truco que lo mantiene simple: el formato del <input type="time">
     * es "HH:MM", exactamente el mismo que usa `float_time`. Forzando
     * `formatType` a 'float_time' la conversión en las dos direcciones la
     * hace Odoo con sus propias funciones, sin cuentas a mano ni problemas
     * con el separador decimal del idioma.
     */
    var HourPicker = AbstractField.extend({
        supportedFieldTypes: ['float'],
        tagName: 'span',
        className: 'o_field_hour_picker',
        events: _.extend({}, AbstractField.prototype.events, {
            'change input': '_onInputChange',
        }),

        /**
         * @override
         */
        init: function () {
            this._super.apply(this, arguments);

            // Hace que _formatValue/_parseValue trabajen en "HH:MM".
            this.formatType = 'float_time';
        },

        /**
         * @override
         * El foco tiene que ir al input, no al <span> contenedor.
         */
        getFocusableElement: function () {
            return this.$input || $();
        },

        /**
         * @override
         * `step: 60` deja elegir minutos exactos y esconde los segundos.
         */
        _renderEdit: function () {
            this.$el.empty();

            this.$input = $('<input/>', {
                type: 'time',
                step: 60,
                class: 'o_input o_field_hour_picker_input',
            });

            this.$input.val(this._formatValue(this.value || 0));
            this.$el.append(this.$input);
        },

        /**
         * @override
         */
        _renderReadonly: function () {
            this.$el.text(this._formatValue(this.value || 0));
        },

        /**
         * Vaciar el campo se toma como 00:00 y no como "sin valor": el
         * campo es Float y no admite nulos.
         *
         * @private
         */
        _onInputChange: function () {
            var value = this.$input.val();

            this._setValue(value || '00:00');
        },
    });

    fieldRegistry.add('hour_picker', HourPicker);

    return HourPicker;
});
