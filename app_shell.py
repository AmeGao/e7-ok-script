"""Startup selection through ok-script's registered application hook."""


class ClientShell:
    def __init__(self, exit_event):
        pass

    def on_show_main_window(self, host):
        from home_tab import OverviewHomeTab

        home = host.findChild(OverviewHomeTab)
        if home is None:
            return
        # CustomTab in 3.0.18 always registers in Game. Move its existing
        # button ahead of Tasks with Qt layout APIs; keep the kit navigation
        # registration, selection, accessibility and compact mode intact.
        if host.tasks_page is not None:
            navigation = host.navigation
            home_key = home.objectName()
            tasks_key = host.tasks_page.objectName()
            entry = navigation.item(home_key) if navigation.has_item(home_key) else None
            tasks_entry = navigation.item(tasks_key) if navigation.has_item(tasks_key) else None
            if entry is not None and tasks_entry is not None:
                section = tasks_entry.parentWidget().layout()
                section.insertWidget(section.indexOf(tasks_entry), entry)
        host.switch_to(home)
