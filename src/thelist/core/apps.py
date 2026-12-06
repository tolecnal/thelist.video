from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "thelist.core"
    label = "core"

    def ready(self) -> None:
        from thelist.core import checks  # noqa: F401
