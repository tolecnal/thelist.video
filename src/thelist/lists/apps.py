from django.apps import AppConfig


class ListsConfig(AppConfig):
    name = "thelist.lists"
    label = "lists"

    def ready(self) -> None:
        from thelist.lists import signals  # noqa: F401 - registers receivers
