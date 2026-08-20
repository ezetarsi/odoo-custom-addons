odoo.define('hr_enhancement.org_chart', function (require) {
    "use strict";

    var AbstractAction = require('web.AbstractAction');
    var core = require('web.core');
    var QWeb = core.qweb;

    var OrgChartAction = AbstractAction.extend({
        template: 'hr_enhancement.OrgChart',

        events: {
            'input .o_org_chart_search': '_onSearch',
            'click .o_org_chart_clear': '_onClearSearch',
            'click .o_org_chart_employee': '_onEmployeeClick',
            'click .o_org_chart_branch_header': '_onToggleBranch',
            'click .o_org_chart_manager_header': '_onToggleManager',
        },

        init: function (parent, action) {
            this._super.apply(this, arguments);

            // Cuando se entra desde la ficha de un empleado, la acción trae
            // su id para abrir el panel ya posicionado en esa persona.
            this.focusEmployeeId = (
                action && action.context && action.context.focus_employee_id
            ) || false;

            // Código del establecimiento: acota el organigrama a una sede
            this.siteCode = (
                action && action.context && action.context.org_chart_site_code
            ) || false;

            this.chartData = {
                managers: [],
                total_employees: 0,
                total_managers: 0,
                total_leaders: 0,
                eventuales: {total: 0, unassigned: 0},
                site_name: '',
                site_code: '',
            };
        },

        willStart: function () {
            var self = this;

            return Promise.all([
                this._super.apply(this, arguments),
                this._fetchChartData().then(function (data) {
                    self.chartData = data;
                }),
            ]);
        },

        start: function () {
            var self = this;

            this.set('title', 'Organigrama');

            return this._super.apply(this, arguments).then(function () {
                if (self.focusEmployeeId) {
                    self._focusEmployee();
                } else {
                    self.$('.o_org_chart_search').focus();
                }
            });
        },

        /**
         * Resalta al empleado que se pidió y lo trae a la vista, abriendo
         * la rama en la que está.
         */
        _focusEmployee: function () {
            var $card = this.$(
                '.o_org_chart_person[data-employee-id="' + this.focusEmployeeId + '"]'
            );

            if (!$card.length) {
                this.$('.o_org_chart_not_found').removeClass('d-none');
                return;
            }

            $card.closest('.o_org_chart_manager')
                .removeClass('o_org_chart_collapsed');
            $card.closest('.o_org_chart_branch')
                .removeClass('o_org_chart_collapsed');

            $card.addClass('o_org_chart_focus');

            var element = $card[0];

            if (element.scrollIntoView) {
                element.scrollIntoView({block: 'center'});
            }
        },

        /**
         * Trae el organigrama ya armado desde el servidor.
         */
        _fetchChartData: function () {
            return this._rpc({
                model: 'hr.org.chart',
                method: 'get_org_chart_data',
                args: [this.siteCode || null],
            });
        },

        /**
         * Abre la ficha del empleado en el formulario de Odoo.
         */
        _onEmployeeClick: function (ev) {
            ev.preventDefault();
            ev.stopPropagation();

            var employeeId = parseInt(
                $(ev.currentTarget).attr('data-employee-id'),
                10
            );

            if (!employeeId) {
                return;
            }

            this.do_action({
                type: 'ir.actions.act_window',
                res_model: 'hr.employee',
                res_id: employeeId,
                views: [[false, 'form']],
                target: 'current',
            });
        },

        _onToggleBranch: function (ev) {
            $(ev.currentTarget)
                .closest('.o_org_chart_branch')
                .toggleClass('o_org_chart_collapsed');
        },

        _onToggleManager: function (ev) {
            $(ev.currentTarget)
                .closest('.o_org_chart_manager')
                .toggleClass('o_org_chart_collapsed');
        },

        _onClearSearch: function () {
            this.$('.o_org_chart_search').val('');
            this._applySearch('');
            this.$('.o_org_chart_search').focus();
        },

        _onSearch: function (ev) {
            this._applySearch($(ev.currentTarget).val() || '');
        },

        /**
         * Resalta las coincidencias y despliega solo las ramas que las
         * contienen. Con el buscador vacío se restablece todo.
         */
        _applySearch: function (term) {
            var self = this;
            var needle = term.trim().toLowerCase();

            this.$('.o_org_chart_no_results').addClass('d-none');

            if (!needle) {
                this.$('.o_org_chart_match').removeClass('o_org_chart_match');
                this.$('.o_org_chart_hidden').removeClass('o_org_chart_hidden');
                this.$('.o_org_chart_collapsed')
                    .removeClass('o_org_chart_collapsed');
                return;
            }

            var matchCount = 0;

            this.$('.o_org_chart_branch').each(function () {
                var $branch = $(this);
                var branchHasMatch = false;

                // El jefe encabeza la rama: se resalta, pero nunca se
                // oculta o el encabezado quedaría vacío.
                var $leader = $branch.find(
                    '.o_org_chart_branch_header .o_org_chart_person'
                );

                if ($leader.length) {
                    var leaderName = ($leader.attr('data-search-name') || '')
                        .toLowerCase();

                    var leaderMatch = leaderName.indexOf(needle) !== -1;

                    $leader.toggleClass('o_org_chart_match', leaderMatch);

                    if (leaderMatch) {
                        branchHasMatch = true;
                        matchCount++;
                    }
                }

                $branch.find('.o_org_chart_employees .o_org_chart_person')
                    .each(function () {
                        var $person = $(this);

                        var name = ($person.attr('data-search-name') || '')
                            .toLowerCase();

                        var isMatch = name.indexOf(needle) !== -1;

                        $person.toggleClass('o_org_chart_match', isMatch);
                        $person.toggleClass('o_org_chart_hidden', !isMatch);

                        if (isMatch) {
                            branchHasMatch = true;
                            matchCount++;
                        }
                    });

                $branch.toggleClass('o_org_chart_hidden', !branchHasMatch);
                $branch.removeClass('o_org_chart_collapsed');
            });

            this.$('.o_org_chart_manager').each(function () {
                var $manager = $(this);

                var hasVisibleBranch = $manager
                    .find('.o_org_chart_branch')
                    .not('.o_org_chart_hidden').length > 0;

                $manager.toggleClass('o_org_chart_hidden', !hasVisibleBranch);
                $manager.removeClass('o_org_chart_collapsed');
            });

            if (!matchCount) {
                self.$('.o_org_chart_no_results').removeClass('d-none');
            }
        },
    });

    core.action_registry.add('hr_org_chart_panel', OrgChartAction);

    return OrgChartAction;
});
