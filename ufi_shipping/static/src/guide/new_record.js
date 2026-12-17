/**
 * Odoo saves the open form when the browser tab is closed or reloaded. On a new record nobody has typed in yet
 * that would leave an empty trip or inspection behind, so an untouched new UFI record is simply dropped.
 */
import { patch } from "@web/core/utils/patch";
import { FormController } from "@web/views/form/form_controller";

patch(FormController.prototype, {
    async beforeUnload(ev) {
        const { model } = this;
        const root = model.root;
        if (root.isNew && !root.dirty && root.resModel.startsWith("ufi.")) {
            // let a field that is being typed in report its text first
            model._urgentSave = true;
            model.bus.trigger("WILL_SAVE_URGENTLY");
            model._urgentSave = false;
            if (!root.dirty) {
                return;
            }
        }
        return super.beforeUnload(ev);
    },
});
