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
            entry = navigation.item(home.objectName())
            tasks_entry = navigation.item(host.tasks_page.objectName())
            section = tasks_entry.parentWidget().layout()
            section.insertWidget(section.indexOf(tasks_entry), entry)
        host.switch_to(home)
