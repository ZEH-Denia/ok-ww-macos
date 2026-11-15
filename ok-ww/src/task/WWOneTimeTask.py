import sys

if sys.platform == 'win32':
    from ok import BrowserInteraction, PostMessageInteraction
else:
    # The browser/PostMessage backends drive Win32 messaging and only exist on
    # Windows; on other platforms the names resolve to an empty tuple so the
    # isinstance() checks below simply stay False.
    BrowserInteraction = ()
    PostMessageInteraction = ()

from src.task.MouseResetTask import MouseResetTask


class WWOneTimeTask:

    def run(self):
        # The mouse-reset trigger is optional: it is filtered out on platforms where it
        # is not offered (macOS), and calling into it unconditionally made every task
        # fail to start with "'NoneType' object has no attribute 'run'".
        mouse_reset_task = self.executor.get_task_by_class(MouseResetTask)
        if mouse_reset_task is not None:
            mouse_reset_task.run()
        if isinstance(self.executor.interaction, PostMessageInteraction):
            self.executor.interaction.activate()
        self.sleep(0.5)
