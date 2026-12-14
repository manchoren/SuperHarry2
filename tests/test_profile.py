from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.utils.html import escape
from django.utils import timezone
from PIL import Image

from superharry.models import ChatSubmission, Conversation, Message, UserProfile


class ProfileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="alex", password="old-password-123")
        self.client.force_login(self.user)

    def test_spanish_settings_and_accounts_use_translated_interface_strings(self):
        UserProfile.objects.create(user=self.user, interface_language="es-419")

        response = self.client.get("/settings/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Configuración")
        self.assertContains(response, "Perfil")
        self.assertContains(response, "Guardar perfil")

        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])
        response = self.client.get("/accounts/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cuentas")
        self.assertContains(response, "Encuentra cuentas que puedes administrar")

    def test_remaining_settings_strings_use_neutral_latin_american_spanish(self):
        UserProfile.objects.create(user=self.user, interface_language="es-419")
        self.user.is_superuser = True
        self.user.save(update_fields=["is_superuser"])

        with patch("superharry.soul.available_route_catalog", return_value={}):
            response = self.client.get("/settings/")

        self.assertContains(response, "Imagen de perfil")
        self.assertContains(response, "Actualizar imagen")
        self.assertContains(response, "Cancelar selección")
        self.assertContains(response, "Elige una imagen PNG o JPEG. Tamaño máximo del archivo:")
        self.assertContains(response, "Contraseña")
        self.assertContains(response, "Mostrar contraseñas")
        self.assertContains(response, "Cambiar contraseña")
        self.assertContains(response, "SOUL.md actual del repositorio (solo lectura)")
        self.assertContains(response, "Guardar límites del espacio de trabajo")
        self.assertContains(response, "Buscar modelos")
        self.assertContains(response, "Nombre o ID del modelo")
        self.assertContains(response, "Todos")
        self.assertContains(response, "Disponible")
        self.assertContains(response, "Deshabilitado")
        self.assertContains(response, "Seleccionar modelos visibles")
        self.assertContains(response, "Habilitar seleccionados")
        self.assertContains(response, "Deshabilitar seleccionados")
        self.assertContains(response, "No se encontraron modelos.")
        self.assertContains(response, "Limpiar búsqueda")

        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"test/model": {"name": "Test model"}},
        ):
            response = self.client.get("/settings/")
        self.assertContains(response, "Guardar disponibilidad")

        response = self.client.post("/settings/", {"action": "avatar", "avatar": self.image()})
        self.assertContains(response, "Imagen de perfil actual")
        self.assertContains(response, "Quitar imagen")

    def test_spanish_issue270_re_review_gettext_gaps(self):
        UserProfile.objects.create(user=self.user, interface_language="es-419")
        self.user.is_superuser = True
        self.user.is_staff = True
        self.user.save(update_fields=["is_superuser", "is_staff"])

        chat_audit = self.client.get("/chat/audit/")
        self.assertContains(chat_audit, "Desde")
        self.assertContains(chat_audit, "Hasta")

        target = get_user_model().objects.create_user(
            username="cuenta-a-eliminar",
            password="synthetic-target-password",
        )
        account_edit = self.client.get(f"/accounts/{target.pk}/edit/")
        self.assertContains(account_edit, "Editar cuenta-a-eliminar")

        password_reset = self.client.get(f"/accounts/{target.pk}/password/")
        self.assertContains(password_reset, "Establece una contraseña nueva para cuenta-a-eliminar")

        required_password = self.client.get("/password/change/")
        self.assertContains(required_password, "Cambiar tu contraseña")

        profile = UserProfile.objects.get_or_create(user=target)[0]
        profile.deletion_pending = True
        profile.save(update_fields=["deletion_pending"])
        pending = self.client.get(f"/accounts/{target.pk}/delete/")
        self.assertContains(pending, "Eliminar la cuenta de forma permanente")

        from superharry.route_admin import ModelEntryForm
        route_form = ModelEntryForm([])
        self.assertEqual(str(route_form.fields["connection"].label), "Conexión existente con proveedor")
        self.assertEqual(str(route_form.fields["model_id"].label), "ID del modelo")
        self.assertEqual(str(route_form.fields["model_name"].label), "Nombre del modelo")

    def test_interface_language_defaults_persists_and_is_scoped_to_signed_in_user(self):
        self.assertFalse(UserProfile.objects.filter(user=self.user).exists())
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.interface_language, "en")
        self.assertContains(response, 'lang="en"', html=False)

        other = get_user_model().objects.create_user(username="other-language", password="other-password")
        UserProfile.objects.create(user=other, interface_language="es-419")

        response = self.client.post("/interface-language/", {"language": "es-419"})
        self.assertEqual(response.status_code, 200)
        self.user.refresh_from_db()
        profile = UserProfile.objects.get(user=self.user)
        self.assertEqual(profile.interface_language, "es-419")
        other.refresh_from_db()
        self.assertEqual(UserProfile.objects.get(user=other).interface_language, "es-419")

        response = self.client.post("/interface-language/", {"language": "fr"})
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertEqual(UserProfile.objects.get(user=self.user).interface_language, "es-419")

    def test_interface_language_endpoint_does_not_write_another_account(self):
        other = get_user_model().objects.create_user(username="other-account", password="other-password")
        response = self.client.post("/interface-language/", {"language": "en", "user": str(other.pk)})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(UserProfile.objects.get(user=self.user).interface_language, "en")
        self.assertFalse(UserProfile.objects.filter(user=other).exists())

    def test_interface_language_request_reports_active_response_state_and_translates_chat_shell(self):
        conversation = Conversation.objects.create(owner=self.user, title="Preserved title")
        Message.objects.create(
            conversation=conversation,
            role="user",
            content="Nombre de usuario supplied text",
        )
        Message.objects.create(
            conversation=conversation,
            role="assistant",
            content="Model output stays original",
        )

        response = self.client.post("/interface-language/", {
            "language": "es-419",
            "active_response": "true",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["language"], "es-419")
        self.assertIs(response.json()["active_response"], True)

        response = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(response, "Archivo")
        self.assertContains(response, "Fuentes")
        self.assertContains(response, "Preserved title")
        self.assertContains(response, "Nombre de usuario supplied text")
        self.assertContains(response, "Model output stays original")

    def test_spanish_chat_navigation_and_appearance_strings_use_audit_wording(self):
        UserProfile.objects.create(user=self.user, interface_language="es-419")
        conversation = Conversation.objects.create(owner=self.user, title="Preserved title")
        prompt = Message.objects.create(
            conversation=conversation,
            role="user",
            content="Preserved prompt",
        )
        retryable = Message.objects.create(
            conversation=conversation,
            role="assistant",
            content="Preserved model output",
            complete=False,
            prompt_id=prompt.pk,
            activity=[
                {
                    "kind": "reasoning",
                    "label": "Reasoning",
                    "state": "interrupted",
                    "segments": ["Synthetic interrupted reasoning"],
                },
                {
                    "kind": "tool",
                    "label": "Synthetic tool",
                    "state": "failed",
                    "operation": "inspect",
                    "outcome": "Synthetic outcome",
                },
            ],
        )
        ChatSubmission.objects.create(
            owner=self.user,
            reply=retryable,
            fingerprint="synthetic-issue-268",
            active=False,
            cancel_requested_at=timezone.now(),
        )

        response = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(response, "Nuevo chat")
        self.assertContains(response, "Mensajes")
        self.assertContains(response, "Conversaciones")
        self.assertContains(response, "Barra lateral de conversaciones")
        self.assertContains(response, "Mostrar u ocultar conversaciones")
        self.assertContains(response, "Ocultar conversaciones")
        self.assertContains(response, "Buscar conversaciones")
        self.assertContains(response, "Buscar conversaciones (próximamente)")
        self.assertContains(response, "Eliminar conversación")
        self.assertContains(response, "Modelo activo")
        self.assertContains(response, "Modelos disponibles")
        self.assertContains(response, "Respuesta incompleta")
        self.assertContains(response, "Apariencia")
        self.assertContains(response, "Sistema")
        self.assertContains(response, "Preserved title")
        self.assertContains(response, "Preserved model output")
        self.assertContains(response, "Respuesta incompleta")
        self.assertContains(response, "Reintentar respuesta")
        self.assertContains(response, "Cancelado")
        self.assertContains(response, "Razonamiento")
        self.assertContains(response, "Interrumpido")
        self.assertContains(response, "acción de herramienta")
        self.assertContains(response, "Falló")
        self.assertContains(response, "Actividad del intento del asistente")

    def test_login_starts_english_temp_selection_and_profile_precedence(self):
        browser = Client()
        response = browser.get("/login/")
        self.assertEqual(response.wsgi_request.interface_language, "en")
        self.assertContains(response, 'lang="en"', html=False)

        response = browser.post("/login/", {
            "username": "alex",
            "password": "wrong-password",
            "interface_language": "es-419",
        })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.interface_language, "es-419")
        self.assertContains(response, 'lang="es-419"', html=False)
        self.assertContains(response, "Por favor, ingresa un nombre de usuario y contrase\u00f1a correctos")

        UserProfile.objects.create(user=self.user, interface_language="en")
        response = browser.post("/login/", {
            "username": "alex",
            "password": "old-password-123",
            "interface_language": "es-419",
        })
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.wsgi_request.interface_language, "en")

    def test_save_profile_updates_only_editable_fields_and_can_clear_them(self):
        response = self.client.post('/settings/', {
            'action': 'profile',
            'first_name': 'Alex',
            'last_name': 'Example',
            'email': 'alex@example.com',
        })
        self.assertContains(response, 'Profile updated.')
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Alex')
        self.assertEqual(self.user.last_name, 'Example')
        self.assertEqual(self.user.email, 'alex@example.com')

        response = self.client.post('/settings/', {
            'action': 'profile',
            'first_name': '',
            'last_name': '',
            'email': '',
        })
        self.assertContains(response, 'Profile updated.')
        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, '')
        self.assertEqual(self.user.last_name, '')
        self.assertEqual(self.user.email, '')

    def test_invalid_email_preserves_submitted_values_without_partial_persistence(self):
        self.user.first_name = 'Before'
        self.user.last_name = 'Persisted'
        self.user.email = 'before@example.com'
        self.user.save(update_fields=['first_name', 'last_name', 'email'])

        response = self.client.post('/settings/', {
            'action': 'profile',
            'first_name': 'Submitted',
            'last_name': 'Also submitted',
            'email': 'not-an-email',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enter a valid email address.')
        self.assertContains(response, 'value="Submitted"')
        self.assertContains(response, 'value="Also submitted"')
        self.assertContains(response, 'value="not-an-email"')

        self.user.refresh_from_db()
        self.assertEqual(self.user.first_name, 'Before')
        self.assertEqual(self.user.last_name, 'Persisted')
        self.assertEqual(self.user.email, 'before@example.com')

    def test_profile_request_cannot_change_username_administration_or_another_account(self):
        other = get_user_model().objects.create_user(
            username='other',
            password='other-password',
            first_name='Other',
            last_name='Account',
            email='other@example.com',
        )
        response = self.client.post('/settings/', {
            'action': 'profile',
            'username': 'forged-username',
            'id': str(other.pk),
            'pk': str(other.pk),
            'first_name': 'Self',
            'last_name': 'Edited',
            'email': 'self@example.com',
            'is_staff': 'true',
            'is_superuser': 'true',
            'groups': '1',
            'user_permissions': '1',
        })
        self.assertContains(response, 'Profile updated.')

        self.user.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.user.username, 'alex')
        self.assertEqual(self.user.first_name, 'Self')
        self.assertEqual(self.user.last_name, 'Edited')
        self.assertEqual(self.user.email, 'self@example.com')
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)
        self.assertFalse(self.user.groups.exists())
        self.assertFalse(self.user.user_permissions.exists())
        self.assertEqual(other.username, 'other')
        self.assertEqual(other.first_name, 'Other')
        self.assertEqual(other.last_name, 'Account')

    def image(self):
        output = BytesIO()
        Image.new("RGB", (500, 300), "blue").save(output, "JPEG")
        return SimpleUploadedFile("avatar.jpg", output.getvalue(), content_type="image/jpeg")

    def test_upload_persist_display_and_remove(self):
        settings_page = self.client.get('/settings/')
        self.assertContains(settings_page, 'avatar-initial')
        self.assertContains(settings_page, 'accept="image/png,image/jpeg"')
        self.assertContains(settings_page, 'Maximum file size: 2.0 MB')
        self.assertNotContains(settings_page, 'Remove image')
        response = self.client.post('/settings/', {'action': 'avatar', 'avatar': self.image()})
        self.assertContains(response, 'Profile image updated')
        self.assertContains(response, 'Remove image')
        self.assertContains(response, 'id="selected-avatar-preview"')
        image = self.client.get('/settings/avatar/')
        self.assertEqual(image['Content-Type'], 'image/png')
        with Image.open(BytesIO(image.content)) as result:
            self.assertEqual(result.size, (256, 154))
        self.assertContains(self.client.get('/'), 'class="user-avatar"')
        self.assertContains(self.client.post('/settings/', {'action': 'avatar', 'avatar': self.image()}), 'Profile image updated')
        other = Client()
        other.force_login(get_user_model().objects.create_user(username='other'))
        self.assertEqual(other.get('/settings/avatar/').status_code, 404)
        self.client.post('/settings/', {'action': 'remove-avatar'})
        self.assertEqual(self.client.get('/settings/avatar/').status_code, 404)
        self.assertNotContains(self.client.get('/settings/'), 'Remove image')

    @override_settings(AVATAR_MAX_BYTES=50)
    def test_invalid_and_oversized_images_are_rejected(self):
        response = self.client.post('/settings/', {'action': 'avatar', 'avatar': self.image()})
        self.assertContains(response, 'size limit')
        response = self.client.post('/settings/', {'action': 'avatar', 'avatar': SimpleUploadedFile('fake.png', b'not an image')})
        self.assertContains(response, 'valid PNG or JPEG')
        self.assertEqual(self.client.get('/settings/avatar/').status_code, 404)

    def test_password_change_and_access_control(self):
        self.assertEqual(Client().get('/settings/avatar/').status_code, 302)
        response = self.client.post('/settings/', {'action': 'password', 'old_password': 'old-password-123', 'new_password1': 'new-password-456', 'new_password2': 'new-password-456'})
        self.assertContains(response, 'Password updated')
        self.assertTrue(self.client.get('/').status_code == 200)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password('new-password-456'))

    def test_settings_merges_avatar_and_password_before_read_only_guidance(self):
        response = self.client.get('/settings/')
        self.assertContains(response, 'aria-labelledby="profile-heading"')
        self.assertContains(response, 'aria-labelledby="password-heading"')
        self.assertContains(response, 'aria-labelledby="agent-heading"')
        self.assertLess(
            response.content.index(b'id="profile"'),
            response.content.index(b'id="password-heading"'),
        )
        self.assertLess(
            response.content.index(b'id="password-heading"'),
            response.content.index(b'id="agent"'),
        )
        self.assertContains(response, 'Current repository-managed SOUL.md (read only)')
        self.assertContains(response, 'readonly')
        self.assertContains(response, 'SOUL.md contains general agent guidance')
        self.assertContains(response, 'Application permissions and safeguards are enforced separately')
        from superharry.soul import guidance
        self.assertContains(response, escape(guidance()))
        self.assertNotContains(response, 'Save guidance')

    def test_password_errors_are_field_specific_and_password_values_are_not_rendered(self):
        response = self.client.post('/settings/', {
            'action': 'password',
            'old_password': 'wrong-old-password',
            'new_password1': 'short',
            'new_password2': 'different',
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["password_form"].errors)
        self.assertContains(response, 'id="id_old_password-errors"')
        self.assertContains(response, 'id="id_new_password2-errors"')
        self.assertContains(response, 'name="old_password"')
        self.assertNotContains(response, 'value="wrong-old-password"')
        self.assertNotContains(response, 'value="short"')
        self.assertNotContains(response, 'value="different"')
