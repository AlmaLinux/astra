import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django_ses.models import BlacklistedEmail
from post_office.models import STATUS as POST_OFFICE_STATUS
from post_office.models import Email as PostOfficeEmail
from post_office.models import Log as PostOfficeLog
from post_office.models import RecipientDeliveryStatus


class DjangoSesUrlsTests(SimpleTestCase):
    def test_event_webhook_url_is_wired(self):
        # Name used by django-ses upstream docs/tests.
        self.assertEqual(reverse('event_webhook'), '/ses/event-webhook/')

    def test_stats_dashboard_url_is_wired(self):
        # Provided by django_ses.urls include.
        self.assertEqual(reverse('django_ses_stats'), '/admin/django-ses/')


class DjangoSesEventWebhookIntegrationTests(TestCase):
    def _delivery_notification(self, *, message_id: str) -> dict[str, str]:
        return {
            "Type": "Notification",
            "Message": json.dumps(
                {
                    "eventType": "Delivery",
                    "mail": {
                        "commonHeaders": {"messageId": message_id},
                    },
                    "delivery": {
                        "recipients": ["alice@example.com"],
                    },
                }
            ),
        }

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=False)
    def test_event_webhook_posts_delivery_and_suppresses_duplicate_replay(self) -> None:
        email = PostOfficeEmail.objects.create(
            from_email="from@example.com",
            to="alice@example.com",
            subject="Webhook test",
            message="Webhook body",
            message_id="<webhook-delivery@example.com>",
            status=POST_OFFICE_STATUS.sent,
        )

        first_response = self.client.post(
            reverse("event_webhook"),
            data=json.dumps(self._delivery_notification(message_id="<webhook-delivery@example.com>")),
            content_type="application/json",
        )
        second_response = self.client.post(
            reverse("event_webhook"),
            data=json.dumps(self._delivery_notification(message_id="<webhook-delivery@example.com>")),
            content_type="application/json",
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)

        email.refresh_from_db()
        self.assertEqual(email.recipient_delivery_status, RecipientDeliveryStatus.DELIVERED)
        self.assertEqual(
            list(PostOfficeLog.objects.filter(email=email).values_list("status", flat=True)),
            [RecipientDeliveryStatus.DELIVERED],
        )


_TRUSTED_ARN = "arn:aws:sns:us-east-1:111111111111:astra"
_OTHER_ARN = "arn:aws:sns:us-east-1:222222222222:attacker"
_CERT_URL = "https://sns.us-east-1.amazonaws.com/SimpleNotificationService-0123abcd.pem"


@override_settings(
    AWS_SNS_EVENT_TRUSTED_TOPIC_ARNS=[_TRUSTED_ARN],
    AWS_SES_ADD_BOUNCE_TO_BLACKLIST=True,
)
class DjangoSesEventWebhookTrustTests(TestCase):
    def _post(self, notification: dict[str, object]):
        return self.client.post(
            reverse("event_webhook"),
            data=json.dumps(notification),
            content_type="application/json",
        )

    def _bounce(self, *, topic_arn: str) -> dict[str, object]:
        return {
            "Type": "Notification",
            "TopicArn": topic_arn,
            "SigningCertURL": _CERT_URL,
            # Present so signature verification gets as far as fetching the certificate.
            "Signature": "eA==",
            "Message": json.dumps(
                {
                    "eventType": "Bounce",
                    "mail": {"commonHeaders": {"messageId": "<x@example.com>"}},
                    "bounce": {
                        "bounceType": "Permanent",
                        "bouncedRecipients": [{"emailAddress": "victim@example.com"}],
                    },
                }
            ),
        }

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=False)
    def test_bounce_from_untrusted_topic_is_rejected(self) -> None:
        response = self._post(self._bounce(topic_arn=_OTHER_ARN))

        self.assertEqual(response.status_code, 400)
        self.assertFalse(BlacklistedEmail.objects.exists())

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=False)
    def test_bounce_from_trusted_topic_blacklists_recipient(self) -> None:
        response = self._post(self._bounce(topic_arn=_TRUSTED_ARN))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(BlacklistedEmail.objects.filter(email="victim@example.com").exists())

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=False)
    def test_subscription_confirmation_from_untrusted_topic_is_not_confirmed(self) -> None:
        notification = {
            "Type": "SubscriptionConfirmation",
            "TopicArn": _OTHER_ARN,
            "SubscribeURL": "https://sns.us-east-1.amazonaws.com/?Action=ConfirmSubscription&Token=abc",
        }
        with patch("django_ses.utils.sns.urlopen") as urlopen:
            response = self._post(notification)

        self.assertEqual(response.status_code, 400)
        urlopen.assert_not_called()

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=True)
    def test_untrusted_topic_is_rejected_before_certificate_fetch(self) -> None:
        with patch("requests.get") as get:
            response = self._post(self._bounce(topic_arn=_OTHER_ARN))

        self.assertEqual(response.status_code, 400)
        get.assert_not_called()

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=True)
    def test_signing_cert_url_outside_sns_pattern_is_rejected_before_fetch(self) -> None:
        notification = self._bounce(topic_arn=_TRUSTED_ARN)
        notification["SigningCertURL"] = "https://sns.us-east-1.amazonaws.com/anything/else.pem"

        with patch("requests.get") as get:
            response = self._post(notification)

        self.assertEqual(response.status_code, 400)
        get.assert_not_called()
        self.assertFalse(BlacklistedEmail.objects.exists())

    @override_settings(
        AWS_SES_VERIFY_EVENT_SIGNATURES=False,
        SES_EVENT_WEBHOOK_RATE_LIMIT=2,
        SES_EVENT_WEBHOOK_RATE_LIMIT_WINDOW_SECONDS=60,
    )
    def test_requests_over_the_per_ip_limit_get_429(self) -> None:
        notification = self._bounce(topic_arn=_TRUSTED_ARN)
        statuses = [self._post(notification).status_code for _ in range(3)]

        self.assertEqual(statuses, [200, 200, 429])

    @override_settings(AWS_SES_VERIFY_EVENT_SIGNATURES=False)
    def test_received_event_without_mail_is_acknowledged(self) -> None:
        notification = {
            "Type": "Notification",
            "TopicArn": _TRUSTED_ARN,
            "Message": json.dumps({"eventType": "Received"}),
        }

        self.assertEqual(self._post(notification).status_code, 200)
