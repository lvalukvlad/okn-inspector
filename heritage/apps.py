from django.apps import AppConfig


class HeritageConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "heritage"

    def ready(self) -> None:
        from django.contrib.auth.signals import user_logged_in, user_login_failed

        from heritage.login_guard import client_ip, note_failure, note_success

        def _fail(sender, request, **kwargs):
            if request is not None:
                note_failure(client_ip(request))

        def _ok(sender, request, **kwargs):
            if request is not None:
                note_success(client_ip(request))

        user_login_failed.connect(_fail, dispatch_uid="heritage.login_fail")
        user_logged_in.connect(_ok, dispatch_uid="heritage.login_ok")
