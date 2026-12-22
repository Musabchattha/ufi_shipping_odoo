def migrate(cr, version):
    """1.9: the menus are regrouped. A menu keeps its old roles on an upgrade, so clear them first:
    the menu file sets the right ones again."""
    cr.execute("""
        DELETE FROM ir_ui_menu_group_rel WHERE menu_id IN (
            SELECT res_id FROM ir_model_data WHERE module = 'ufi_shipping' AND model = 'ir.ui.menu')""")
