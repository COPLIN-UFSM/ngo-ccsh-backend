from unittest.mock import patch

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.cache import cache
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from entidades.models import Cargo, Pessoa, PessoaSIE, Servidor
from ngo_ccsh import settings
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken
from usuarios.models import Usuario

from autenticacao.services import send_email_reset_password


class AuthenticationBaseTestCase(APITestCase):
    def setUp(self):
        self.cargo_professor = Cargo.objects.create(cargo="Professor")
        pessoa_ativa_sie = PessoaSIE.objects.create(
            nome_pessoa="Loki", cpf="00000000000", rg="00000000000"
        )
        self.pessoa_ativa = Pessoa.objects.create(
            nome_pessoa="Loki",
            cpf="00000000000",
            rg="00000000000",
            pessoa_sie=pessoa_ativa_sie,
        )
        pessoa_inativa_sie = PessoaSIE.objects.create(
            nome_pessoa="Odin", cpf="00000000001", rg="00000000001"
        )
        self.pessoa_inativa = Pessoa.objects.create(
            nome_pessoa="Odin",
            cpf="00000000001",
            rg="00000000001",
            pessoa_sie=pessoa_inativa_sie,
        )
        self.servidor_ativo_1 = Servidor.objects.create(
            pessoa=self.pessoa_ativa,
            matricula="123456789",
            cargo=self.cargo_professor,
            ativo=True,
        )
        self.servidor_ativo_2 = Servidor.objects.create(
            pessoa=self.pessoa_inativa,
            matricula="987654321",
            cargo=self.cargo_professor,
            ativo=True,
        )
        self.usuario_ativo_raw_password = "1234"
        self.usuario_inativo_raw_password = "1234"

        self.usuario_ativo = Usuario.objects.create_user(
            cpf=self.servidor_ativo_1.pessoa.cpf,
            email="loki@gmail.com",
            password=self.usuario_ativo_raw_password,
            ativo=True,
        )
        self.usuario_inativo = Usuario.objects.create_user(
            cpf=self.servidor_ativo_2.pessoa.cpf,
            email="odin@gmail.com",
            password=self.usuario_inativo_raw_password,
            ativo=False,
        )


class LoginViewTestCase(AuthenticationBaseTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("autenticacao:login")

    def test_login_cpf_not_provided(self):
        data = {
            "senha": self.usuario_ativo.password,
        }
        response = self.client.post(self.url, data=data)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_login_password_not_provided(self):
        data = {
            "cpf": self.usuario_ativo.pessoa.cpf,
        }
        response = self.client.post(self.url, data=data)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_login_wrong_password(self):
        data = {
            "cpf": self.usuario_ativo.pessoa.cpf,
            "senha": self.usuario_ativo_raw_password + "!",
        }
        response = self.client.post(self.url, data=data)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_wrong_username(self):
        data = {
            "cpf": str(self.usuario_ativo.pessoa.cpf)[:-1] + "!",
            "senha": self.usuario_ativo_raw_password,
        }
        response = self.client.post(self.url, data=data)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_user_not_active(self):
        response = self.client.post(
            self.url,
            data={
                "cpf": self.usuario_inativo.pessoa.cpf,
                "senha": self.usuario_inativo_raw_password,
            },
        )
        print(response.data)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_user_active(self):
        data = {
            "cpf": self.usuario_ativo.pessoa.cpf,
            "senha": self.usuario_ativo_raw_password,
        }
        response = self.client.post(self.url, data=data)
        self.assertIn("token", response.data)
        self.assertIn("refresh", response.data)
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_login_is_throttled(self):
        cache.clear()
        data = {"cpf": self.usuario_ativo.cpf, "senha": "incorrect"}
        with patch.object(
            ScopedRateThrottle,
            "THROTTLE_RATES",
            {"login": "1/minute", "password_recovery": "1/minute"},
        ):
            first = self.client.post(self.url, data=data)
            second = self.client.post(self.url, data=data)

        self.assertEqual(first.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(second.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_refresh_reuses_refresh_token_without_rotation(self):
        login = self.client.post(
            self.url,
            data={
                "cpf": self.usuario_ativo.pessoa.cpf,
                "senha": self.usuario_ativo_raw_password,
            },
        )

        response = self.client.post(
            reverse("autenticacao:token_refresh"),
            data={"refresh": login.data["refresh"]},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertIn("access", response.data)
        self.assertIn("access", response.data)
        self.assertNotIn("refresh", response.data)

        reused = self.client.post(
            reverse("autenticacao:token_refresh"),
            data={"refresh": login.data["refresh"]},
            format="json",
        )
        self.assertEqual(reused.status_code, status.HTTP_200_OK, reused.data)

    def test_inactive_user_cannot_use_previously_issued_tokens(self):
        access = AccessToken.for_user(user=self.usuario_ativo)
        refresh = RefreshToken.for_user(user=self.usuario_ativo)
        self.usuario_ativo.ativo = False
        self.usuario_ativo.save(update_fields=["ativo"])

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        protected = self.client.get(reverse("usuarios:user_list"))
        self.assertEqual(protected.status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.credentials()
        refreshed = self.client.post(
            reverse("autenticacao:token_refresh"),
            data={"refresh": str(refresh)},
            format="json",
        )
        self.assertEqual(refreshed.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_login_unauthorized_methods(self):
        response_get = self.client.get(self.url)
        response_patch = self.client.patch(self.url)
        response_delete = self.client.delete(self.url)

        self.assertEqual(response_get.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(response_patch.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(
            response_delete.status_code, status.HTTP_405_METHOD_NOT_ALLOWED
        )


class RecoverPasswordViewTestCase(AuthenticationBaseTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("autenticacao:recuperar_senha")

    def test_recover_password_without_email(self):
        response = self.client.post(self.url, data={})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_recover_password_with_unknown_email(self):
        response = self.client.post(
            self.url, data={"email": self.usuario_ativo.email + "!"}
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_recover_password_with_valid_email(self):
        response = self.client.post(self.url, data={"email": self.usuario_ativo.email})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)

    def test_recovery_response_does_not_reveal_account_status(self):
        unknown = self.client.post(self.url, data={"email": "unknown@example.com"})
        inactive = self.client.post(
            self.url, data={"email": self.usuario_inativo.email}
        )
        active = self.client.post(self.url, data={"email": self.usuario_ativo.email})

        self.assertEqual(
            [unknown.status_code, inactive.status_code, active.status_code],
            [status.HTTP_200_OK] * 3,
        )
        self.assertEqual(unknown.data, inactive.data)
        self.assertEqual(inactive.data, active.data)
        self.assertEqual(len(mail.outbox), 1)

    def test_password_recovery_is_throttled(self):
        cache.clear()
        with patch.object(
            ScopedRateThrottle,
            "THROTTLE_RATES",
            {"login": "1/minute", "password_recovery": "1/minute"},
        ):
            first = self.client.post(self.url, data={"email": "unknown@example.com"})
            second = self.client.post(self.url, data={"email": "unknown@example.com"})

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_429_TOO_MANY_REQUESTS)


class AuthenticationSchemaTestCase(APITestCase):
    def test_authentication_operations_document_request_fields_and_public_access(self):
        response = self.client.get("/schema/")

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        schema = response.data

        login = schema["paths"]["/autenticacao/login/"]["post"]
        login_request_schema = login["requestBody"]["content"]["application/json"][
            "schema"
        ]
        login_request = schema["components"]["schemas"][
            login_request_schema["$ref"].rsplit("/", 1)[-1]
        ]
        self.assertEqual(set(login_request["properties"]), {"cpf", "senha"})
        self.assertNotIn("security", login)

        recover = schema["paths"]["/autenticacao/recuperar-senha/"]["post"]
        recover_request_schema = recover["requestBody"]["content"]["application/json"][
            "schema"
        ]
        recover_request = schema["components"]["schemas"][
            recover_request_schema["$ref"].rsplit("/", 1)[-1]
        ]
        self.assertEqual(set(recover_request["properties"]), {"email"})
        self.assertNotIn("security", recover)

        change_password = schema["paths"]["/usuarios/{id}/senha/"]["patch"]
        password_request_schema = change_password["requestBody"]["content"][
            "application/json"
        ]["schema"]
        password_request = schema["components"]["schemas"][
            password_request_schema["$ref"].rsplit("/", 1)[-1]
        ]
        self.assertEqual(
            set(password_request["properties"]),
            {"senha_atual", "senha", "senha2"},
        )

        reset = schema["paths"]["/autenticacao/redefinir-senha/"]["post"]
        reset_request_schema = reset["requestBody"]["content"]["application/json"][
            "schema"
        ]
        reset_request = schema["components"]["schemas"][
            reset_request_schema["$ref"].rsplit("/", 1)[-1]
        ]
        self.assertEqual(
            set(reset_request["properties"]),
            {"uid", "token", "senha", "senha2"},
        )
        self.assertNotIn("security", reset)


class PasswordResetServiceTest(AuthenticationBaseTestCase):
    def test_send_email_reset_password_success(self):
        uid = urlsafe_base64_encode(force_bytes(self.usuario_ativo.pk))
        token = default_token_generator.make_token(self.usuario_ativo)
        send_email_reset_password(self.usuario_ativo, uid, token)

        self.assertEqual(len(mail.outbox), 1)
        email = mail.outbox[0]

        self.assertEqual(
            email.subject, f"{settings.APP_FULL_NAME} - Recuperação de Senha"
        )
        self.assertEqual(email.to, [self.usuario_ativo.email])

        self.assertIn(token, email.body)  # type: ignore
        self.assertIn(f"uid={uid}", email.body)  # type: ignore

    def test_reset_token_cannot_authenticate_other_endpoints_or_be_reused(self):
        uid = urlsafe_base64_encode(force_bytes(self.usuario_ativo.pk))
        token = default_token_generator.make_token(self.usuario_ativo)
        reset_url = reverse("autenticacao:redefinir_senha")
        payload = {
            "uid": uid,
            "token": token,
            "senha": "NewDifferentStrongPass!53",
            "senha2": "NewDifferentStrongPass!53",
        }

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        protected = self.client.get(reverse("usuarios:user_list"))
        self.assertEqual(protected.status_code, status.HTTP_401_UNAUTHORIZED)
        self.client.credentials()

        reset = self.client.post(reset_url, data=payload, format="json")
        self.assertEqual(reset.status_code, status.HTTP_200_OK, reset.data)
        self.usuario_ativo.refresh_from_db()
        self.assertTrue(self.usuario_ativo.check_password("NewDifferentStrongPass!53"))

        reused = self.client.post(reset_url, data=payload, format="json")
        self.assertEqual(reused.status_code, status.HTTP_400_BAD_REQUEST)
