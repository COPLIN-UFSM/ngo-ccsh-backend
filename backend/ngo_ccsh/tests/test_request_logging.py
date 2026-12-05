from django.conf import settings
from django.test import Client, SimpleTestCase, override_settings
from django.urls import path


def _raise_test_error(_request):
    raise RuntimeError("expected traceback in request log")


urlpatterns = [path("test-error/", _raise_test_error)]


class RequestErrorLoggingTestCase(SimpleTestCase):
    def test_unhandled_request_exception_is_written_to_configured_stream(self):
        request_logger = settings.LOGGING["loggers"]["django.request"]
        console_handler = settings.LOGGING["handlers"]["console_errors"]
        self.assertIn("console_errors", request_logger["handlers"])
        self.assertEqual(console_handler["stream"], "ext://sys.stderr")

        with override_settings(
            DEBUG=False,
            ROOT_URLCONF=__name__,
        ):
            with self.assertLogs("django.request", level="ERROR") as captured:
                response = Client(raise_request_exception=False).get("/test-error/")

        self.assertEqual(response.status_code, 500)
        self.assertTrue(
            any(
                record.exc_info is not None
                and isinstance(record.exc_info[1], RuntimeError)
                and str(record.exc_info[1]) == "expected traceback in request log"
                for record in captured.records
            )
        )
