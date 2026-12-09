from rest_framework import serializers


class LoginRequestSerializer(serializers.Serializer):
    """Campos aceitos pelo endpoint de login."""

    cpf = serializers.CharField(
        help_text="CPF cadastrado para o usuário.",
        trim_whitespace=False,
    )
    senha = serializers.CharField(
        help_text="Senha do usuário.",
        trim_whitespace=False,
        write_only=True,
    )


class LoginResponseSerializer(serializers.Serializer):
    """Tokens retornados após uma autenticação bem-sucedida."""

    refresh = serializers.CharField()
    token = serializers.CharField(help_text="Token JWT de acesso.")


class EmailRequestSerializer(serializers.Serializer):
    """Endereço de email usado para iniciar a recuperação de senha."""

    email = serializers.CharField(
        help_text="Email cadastrado para o usuário.",
        trim_whitespace=False,
    )


class PasswordResetConfirmSerializer(serializers.Serializer):
    """Campos aceitos para confirmar a redefinição de senha."""

    uid = serializers.CharField()
    token = serializers.CharField()
    senha = serializers.CharField(write_only=True, trim_whitespace=False)
    senha2 = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        if attrs["senha"] != attrs["senha2"]:
            raise serializers.ValidationError({"senha2": "As senhas não são iguais."})
        return attrs


class DetailResponseSerializer(serializers.Serializer):
    """Mensagem textual retornada pelas respostas de autenticação."""

    detail = serializers.CharField()
