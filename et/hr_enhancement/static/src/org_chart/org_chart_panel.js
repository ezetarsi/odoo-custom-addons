import { Component, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

/**
 * Organigrama de RRHH: Gerente -> Jefe de Área -> Empleados fijos.
 *
 * El árbol ya viene armado desde `hr.org.chart.get_org_chart_data`; acá solo
 * se dibuja, se filtra con el buscador y se pliegan las ramas. La visibilidad
 * sale del estado (término buscado y ramas plegadas), no de clases que se
 * agregan a mano sobre el DOM como en la versión legacy.
 *
 * Contexto de la acción:
 * - `org_chart_site_code`: acota el organigrama a un establecimiento.
 * - `focus_employee_id`: abre posicionado en esa persona (botón de la ficha).
 */
export class HrOrgChartPanel extends Component {
    static template = "hr_enhancement.OrgChartPanel";
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");

        const context = this.props.action.context || {};
        this.siteCode = context.org_chart_site_code || false;
        this.focusEmployeeId = context.focus_employee_id || false;

        this.rootRef = useRef("root");
        this.searchRef = useRef("search");

        this.state = useState({
            data: null,
            term: "",
            // clave de gerente ('m<id>') o de rama ('b<key>') -> plegada
            collapsed: {},
        });

        onWillStart(async () => {
            this.state.data = await this.orm.call("hr.org.chart", "get_org_chart_data", [
                this.siteCode || null,
            ]);
        });

        onMounted(() => {
            if (this.focusEmployeeId) {
                const card = this.rootRef.el.querySelector(
                    `[data-employee-id="${this.focusEmployeeId}"]`
                );
                card?.scrollIntoView({ block: "center" });
            } else {
                this.searchRef.el?.focus();
            }
        });
    }

    get data() {
        return this.state.data;
    }

    get needle() {
        return this.state.term.trim().toLowerCase();
    }

    /** El empleado pedido desde la ficha no está en este organigrama. */
    get focusNotFound() {
        const id = this.focusEmployeeId;
        if (!id) {
            return false;
        }
        return !this.data.managers.some((manager) =>
            manager.branches.some(
                (branch) =>
                    (branch.leader && branch.leader.id === id) ||
                    branch.employees.some((employee) => employee.id === id)
            )
        );
    }

    get hasNoResults() {
        return !!this.needle && !this.data.managers.some((m) => this.isManagerVisible(m));
    }

    isMatch(name) {
        return !!this.needle && (name || "").toLowerCase().includes(this.needle);
    }

    // Con el buscador activo se muestran solo las coincidencias. Al jefe que
    // encabeza la rama se lo resalta pero nunca se lo oculta, o el encabezado
    // quedaría vacío.
    isEmployeeVisible(employee) {
        return !this.needle || this.isMatch(employee.name);
    }

    isBranchVisible(branch) {
        if (!this.needle) {
            return true;
        }
        return (
            (branch.leader && this.isMatch(branch.leader.name)) ||
            branch.employees.some((employee) => this.isMatch(employee.name))
        );
    }

    isManagerVisible(manager) {
        return manager.branches.some((branch) => this.isBranchVisible(branch));
    }

    isCollapsed(key) {
        return !!this.state.collapsed[key];
    }

    toggle(key) {
        this.state.collapsed[key] = !this.state.collapsed[key];
    }

    onSearchInput(ev) {
        this.state.term = ev.target.value;
        // Buscar despliega todo, igual que antes: una coincidencia dentro de
        // una rama plegada no se vería.
        this.state.collapsed = {};
    }

    clearSearch() {
        this.state.term = "";
        this.state.collapsed = {};
        this.searchRef.el?.focus();
    }

    openEmployee(employeeId) {
        if (!employeeId) {
            return;
        }
        this.actionService.doAction({
            type: "ir.actions.act_window",
            res_model: "hr.employee",
            res_id: employeeId,
            views: [[false, "form"]],
            target: "current",
        });
    }

    avatarUrl(employeeId) {
        return `/web/image/hr.employee/${employeeId}/avatar_128`;
    }
}

registry.category("actions").add("hr_org_chart_panel", HrOrgChartPanel);
