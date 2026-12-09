from datetime import datetime as dt

from django.contrib.auth.tokens import default_token_generator
from django.core.exceptions import ImproperlyConfigured
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.encoding import force_bytes
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_encode
from ngo_ccsh import settings


def trigger_password_reset_flow(user):
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    send_email_reset_password(user=user, uid=uid, token=token)


def send_email_reset_password(user, uid, token):
    if not settings.FRONTEND_URL:
        raise ImproperlyConfigured(
            "FRONTEND_URL deve estar configurada para enviar links de redefinição."
        )
    frontend_url = settings.FRONTEND_URL.rstrip("/")
    link = f"{frontend_url}/trocar-senha/?uid={uid}&token={token}"

    context = {
        "app_full_name": settings.APP_FULL_NAME,
        "app_short_name": settings.APP_SHORT_NAME,
        "cpf": user.cpf,
        "user_full_name": user.nome_pessoa,
        "link": link,
        "year": dt.now().year,
    }
    html_content = render_to_string("email/recuperar_email.html", context)
    text_content = strip_tags(html_content)
    text_content += f"\n\nLink para recuperação: {link}"

    msg = EmailMultiAlternatives(
        subject=f"{settings.APP_FULL_NAME} - Recuperação de Senha",
        body=text_content,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[user.email],
        headers={
            "List-Unsubscribe": f"<mailto:{settings.DEFAULT_FROM_EMAIL}>",
        },
    )
    msg.attach_alternative(html_content, "text/html")
    msg.send()
