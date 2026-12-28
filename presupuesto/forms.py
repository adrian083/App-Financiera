from django import forms
from django.contrib.auth.models import User

from core.currency import moneda_choices
from core.form_styles import FORM_INPUT, FORM_INPUT_COP, FORM_INPUT_LG, FORM_INPUT_SM
from core.utils.moneda import parse_cop
from presupuesto.models import (
    Categoria,
    ConfiguracionUsuario,
    GastoFijoPlantilla,
    Subcategoria,
)


class PerfilUsuarioForm(forms.ModelForm):
    """Editar datos básicos de la cuenta del usuario."""

    class Meta:
        model = User
        fields = ['first_name', 'email']
        widgets = {
            'first_name': forms.TextInput(attrs={
                'class': FORM_INPUT,
                'placeholder': 'Tu nombre',
            }),
            'email': forms.EmailInput(attrs={
                'class': FORM_INPUT,
                'placeholder': 'tu@correo.com',
            }),
        }
        labels = {
            'first_name': 'Nombre',
            'email': 'Correo electrónico',
        }


class PerfilAvatarForm(forms.ModelForm):
    """Seleccionar el avatar predeterminado o subir una foto de perfil."""

    eliminar_foto = forms.BooleanField(required=False, widget=forms.HiddenInput())

    class Meta:
        model = ConfiguracionUsuario
        fields = ['avatar', 'foto_perfil']
        widgets = {
            'avatar': forms.HiddenInput(),
            'foto_perfil': forms.ClearableFileInput(attrs={
                'accept': 'image/*',
                'class': 'hidden',
                'id': 'id_foto_perfil',
            }),
        }

    def save(self, commit=True):
        config = super().save(commit=False)
        if self.cleaned_data.get('eliminar_foto'):
            if config.foto_perfil:
                config.foto_perfil.delete(save=False)
            config.foto_perfil = None
        if commit:
            config.save()
        return config


class MontoCOPField(forms.CharField):
    def __init__(self, *args, allow_zero=True, min_value=0, **kwargs):
        self.allow_zero = allow_zero
        self.min_value = min_value
        super().__init__(*args, **kwargs)

    def to_python(self, value):
        if value in self.empty_values:
            if self.allow_zero and not self.required:
                from decimal import Decimal
                return Decimal('0')
            return None
        return parse_cop(value)

    def validate(self, value):
        super().validate(value)
        if value is None and not self.required:
            return
        if value is not None:
            from decimal import Decimal
            if not self.allow_zero and value <= Decimal('0'):
                raise forms.ValidationError('El monto debe ser mayor a 0.')
            if self.min_value is not None and value < Decimal(str(self.min_value)):
                raise forms.ValidationError(f'El monto no puede ser menor a {self.min_value}.')


class ConfiguracionForm(forms.ModelForm):
    salario_base = MontoCOPField(
        label='Salario base mensual (0 si no tienes ingreso fijo)',
        required=False,
        allow_zero=True,
        min_value=0,
        widget=forms.TextInput(attrs={
            'class': FORM_INPUT_COP,
            'placeholder': '$ 0',
            'data-cop': 'true',
            'data-allow-zero': 'true',
        }),
    )
    moneda = forms.ChoiceField(
        label='Moneda de visualización',
        choices=moneda_choices(),
        widget=forms.Select(attrs={'class': FORM_INPUT}),
    )

    class Meta:
        model = ConfiguracionUsuario
        fields = ['salario_base', 'moneda', 'dia_corte', 'dias_plazo_tolerancia']
        widgets = {
            'dia_corte': forms.NumberInput(attrs={
                'class': FORM_INPUT,
                'min': 1, 'max': 31,
            }),
            'dias_plazo_tolerancia': forms.NumberInput(attrs={
                'class': FORM_INPUT,
                'min': 0, 'max': 15,
            }),
        }
        labels = {
            'dia_corte': 'Día de corte/pago',
            'dias_plazo_tolerancia': 'Días de plazo/tolerancia',
        }
        help_texts = {
            'moneda': 'Solo cambia el símbolo mostrado; no convierte los montos guardados.',
            'dias_plazo_tolerancia': 'Días extra para confirmar pago cuando el día de corte cae en fin de semana o festivo.',
        }


class CategoriaForm(forms.ModelForm):
    class Meta:
        model = Categoria
        fields = ['nombre', 'color', 'activa']
        widgets = {
            'nombre': forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Vivienda, Alimentación...'}),
            'color': forms.TextInput(attrs={'type': 'color', 'class': 'h-10 w-16 rounded border border-slate-300 dark:border-slate-600 cursor-pointer'}),
            'activa': forms.CheckboxInput(attrs={'class': 'rounded border-slate-300 dark:border-slate-600'}),
        }


class SubcategoriaForm(forms.ModelForm):
    class Meta:
        model = Subcategoria
        fields = ['categoria', 'nombre', 'activa']
        widgets = {
            'categoria': forms.Select(attrs={'class': FORM_INPUT}),
            'nombre': forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Supermercado, Domicilios...'}),
            'activa': forms.CheckboxInput(attrs={'class': 'rounded border-slate-300 dark:border-slate-600'}),
        }

    def __init__(self, *args, usuario=None, **kwargs):
        super().__init__(*args, **kwargs)
        if usuario:
            self.fields['categoria'].queryset = Categoria.objects.filter(usuario=usuario, activa=True)


class MovimientoForm(forms.Form):
    monto = MontoCOPField(
        label='Monto',
        allow_zero=False,
        widget=forms.TextInput(attrs={'class': FORM_INPUT_COP, 'data-cop': 'true', 'placeholder': '$ 0'}),
    )
    descripcion = forms.CharField(
        label='Descripción',
        max_length=300,
        widget=forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Almuerzo de trabajo'}),
    )
    categoria = forms.ModelChoiceField(
        queryset=Categoria.objects.none(),
        required=False,
        label='Categoría',
        widget=forms.Select(attrs={'class': FORM_INPUT, 'id': 'id_categoria'}),
    )
    subcategoria = forms.ModelChoiceField(
        queryset=Subcategoria.objects.none(),
        required=False,
        label='Subcategoría (opcional)',
        widget=forms.Select(attrs={'class': FORM_INPUT, 'id': 'id_subcategoria'}),
    )
    es_gasto_fijo = forms.BooleanField(
        required=False,
        label='Guardar también como plantilla de gasto fijo',
        widget=forms.CheckboxInput(attrs={'class': 'rounded border-slate-300 dark:border-slate-600'}),
    )

    def __init__(self, *args, usuario=None, **kwargs):
        super().__init__(*args, **kwargs)
        if usuario:
            self.fields['categoria'].queryset = Categoria.objects.filter(
                usuario=usuario, activa=True,
            )
            self.fields['subcategoria'].queryset = Subcategoria.objects.filter(
                usuario=usuario, activa=True,
            )


class EnvioAhorroForm(forms.Form):
    monto = MontoCOPField(
        label='Monto',
        allow_zero=False,
        widget=forms.TextInput(attrs={'class': FORM_INPUT_COP, 'data-cop': 'true', 'placeholder': '$ 0'}),
    )
    descripcion = forms.CharField(
        label='Descripción',
        max_length=300,
        widget=forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Aporte para fondo de emergencia'}),
    )


class IngresoForm(forms.Form):
    monto = MontoCOPField(
        label='Monto',
        allow_zero=False,
        widget=forms.TextInput(attrs={'class': FORM_INPUT_COP, 'data-cop': 'true', 'placeholder': '$ 0'}),
    )
    descripcion = forms.CharField(
        label='Descripción',
        max_length=300,
        widget=forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Pago de freelance, bono, venta'}),
    )


class GastoFijoPlantillaForm(forms.ModelForm):
    monto = MontoCOPField(
        label='Monto mensual',
        allow_zero=False,
        widget=forms.TextInput(attrs={'class': FORM_INPUT_COP, 'data-cop': 'true', 'placeholder': '$ 0'}),
    )

    class Meta:
        model = GastoFijoPlantilla
        fields = ['descripcion', 'monto', 'categoria', 'subcategoria', 'frecuencia', 'activa']
        widgets = {
            'descripcion': forms.TextInput(attrs={'class': FORM_INPUT, 'placeholder': 'Ej. Arriendo, Internet'}),
            'categoria': forms.Select(attrs={'class': FORM_INPUT, 'id': 'id_gf_categoria'}),
            'subcategoria': forms.Select(attrs={'class': FORM_INPUT, 'id': 'id_gf_subcategoria'}),
            'frecuencia': forms.Select(attrs={'class': FORM_INPUT}),
            'activa': forms.CheckboxInput(attrs={'class': 'rounded border-slate-300 dark:border-slate-600'}),
        }

    def __init__(self, *args, usuario=None, **kwargs):
        super().__init__(*args, **kwargs)
        if usuario:
            self.fields['categoria'].queryset = Categoria.objects.filter(usuario=usuario, activa=True)
            self.fields['subcategoria'].queryset = Subcategoria.objects.filter(usuario=usuario, activa=True)
            self.fields['subcategoria'].required = False


class CierreCicloForm(forms.Form):
    nuevo_salario = MontoCOPField(
        label='Salario para el nuevo ciclo (puede ser $ 0)',
        required=False,
        allow_zero=True,
        min_value=0,
        widget=forms.TextInput(attrs={
            'class': FORM_INPUT_COP,
            'data-cop': 'true',
            'data-allow-zero': 'true',
            'placeholder': '$ 0',
        }),
    )


class ConfirmarGastoFijoForm(forms.Form):
    movimiento_id = forms.IntegerField(widget=forms.HiddenInput())
    monto = MontoCOPField(
        allow_zero=True,
        widget=forms.TextInput(attrs={
            'class': f'{FORM_INPUT_SM} w-40',
            'data-cop': 'true',
        }),
    )
