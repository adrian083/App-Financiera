from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models
from django.db.models import Sum
from django.utils import timezone

from core.utils.fechas import etiqueta_ciclo, fin_ciclo, inicio_ciclo_para_fecha


class ConfiguracionUsuario(models.Model):
    """Configuración financiera por usuario."""

    usuario = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name='configuracion',
    )
    salario_base = models.DecimalField(
        max_digits=14, decimal_places=0, default=Decimal('0'),
        verbose_name='Salario base mensual',
    )
    dia_corte = models.PositiveSmallIntegerField(
        default=30,
        verbose_name='Día de corte/pago',
    )
    dias_plazo_tolerancia = models.IntegerField(
        default=3,
        verbose_name='Días de plazo/tolerancia',
    )
    moneda = models.CharField(
        max_length=3,
        default='COP',
        verbose_name='Moneda de visualización',
    )
    configurado = models.BooleanField(default=False)
    ha_visto_tutorial = models.BooleanField(default=False)
    avatar = models.CharField(
        max_length=30,
        default='inicial',
        verbose_name='Avatar de perfil',
    )
    foto_perfil = models.ImageField(
        upload_to='perfiles/',
        null=True,
        blank=True,
        verbose_name='Foto de perfil',
    )

    # Avatares predeterminados basados en iconos SVG (Font Awesome) + gradientes.
    # Evita el manejo de archivos MEDIA / Pillow.
    AVATARES = {
        'inicial': {'icon': None, 'gradient': 'from-fintech-cyan to-fintech-emerald'},
        'zorro': {'icon': 'fa-solid fa-cat', 'gradient': 'from-orange-500 to-amber-400'},
        'cohete': {'icon': 'fa-solid fa-rocket', 'gradient': 'from-fintech-cyan to-blue-500'},
        'rayo': {'icon': 'fa-solid fa-bolt', 'gradient': 'from-amber-400 to-yellow-500'},
        'corona': {'icon': 'fa-solid fa-crown', 'gradient': 'from-yellow-500 to-amber-400'},
        'planta': {'icon': 'fa-solid fa-seedling', 'gradient': 'from-fintech-emerald to-green-500'},
        'diamante': {'icon': 'fa-solid fa-gem', 'gradient': 'from-fintech-cyan to-teal-400'},
        'fuego': {'icon': 'fa-solid fa-fire', 'gradient': 'from-fintech-rose to-orange-500'},
        'astronauta': {'icon': 'fa-solid fa-user-astronaut', 'gradient': 'from-indigo-500 to-fintech-cyan'},
        'robot': {'icon': 'fa-solid fa-robot', 'gradient': 'from-slate-500 to-fintech-cyan'},
    }

    class Meta:
        verbose_name = 'Configuración de usuario'
        verbose_name_plural = 'Configuraciones de usuario'

    def __str__(self):
        return f'Config {self.usuario.username} (corte día {self.dia_corte})'

    @classmethod
    def obtener(cls, usuario):
        obj, _ = cls.objects.get_or_create(usuario=usuario)
        return obj

    def avatar_info(self):
        """Devuelve la configuración visual del avatar seleccionado."""
        return self.AVATARES.get(self.avatar, self.AVATARES['inicial'])

    @property
    def tiene_foto(self):
        """True si el usuario subió una foto de perfil válida."""
        return bool(self.foto_perfil and getattr(self.foto_perfil, 'name', ''))

    @classmethod
    def avatares_disponibles(cls):
        """Lista de tuplas (clave, config) para renderizar el selector."""
        return list(cls.AVATARES.items())


class WidgetConfiguracion(models.Model):
    """Configuración de widgets personalizados del dashboard."""
    
    usuario = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name='widget_config',
    )
    
    # Widgets disponibles y su orden (JSON con lista de IDs de widgets)
    widgets_activos = models.JSONField(
        default=list,
        verbose_name='Widgets activos y orden',
    )
    
    class Meta:
        verbose_name = 'Configuración de widgets'
        verbose_name_plural = 'Configuraciones de widgets'
    
    def __str__(self):
        return f'Widgets de {self.usuario.username}'
    
    @classmethod
    def obtener(cls, usuario):
        config, _ = cls.objects.get_or_create(usuario=usuario)
        return config
    
    def widgets_por_defecto(self):
        """Retorna la configuración por defecto de widgets."""
        return [
            'saldo_disponible',
            'gastos_categoria',
            'presupuesto_gastado',
            'ahorros_resumen',
            'inversiones_activas',
            'proximos_pagos',
        ]


class Categoria(models.Model):
    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='categorias',
    )
    nombre = models.CharField(max_length=80)
    color = models.CharField(max_length=7, default='#6366f1')
    activa = models.BooleanField(default=True)
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['orden', 'nombre']
        verbose_name = 'Categoría'
        verbose_name_plural = 'Categorías'
        unique_together = [['usuario', 'nombre']]

    def __str__(self):
        return self.nombre


class Subcategoria(models.Model):
    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='subcategorias',
    )
    categoria = models.ForeignKey(
        Categoria, on_delete=models.CASCADE, related_name='subcategorias',
    )
    nombre = models.CharField(max_length=80)
    activa = models.BooleanField(default=True)
    orden = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['orden', 'nombre']
        verbose_name = 'Subcategoría'
        verbose_name_plural = 'Subcategorías'
        unique_together = [['categoria', 'nombre']]

    def __str__(self):
        return f'{self.categoria.nombre} - {self.nombre}'


class CicloMensual(models.Model):
    ACTIVO = 'activo'
    CERRADO = 'cerrado'
    PENDIENTE = 'pendiente'
    ESTADOS = [
        (ACTIVO, 'Activo'),
        (CERRADO, 'Cerrado'),
        (PENDIENTE, 'Pendiente de confirmación'),
    ]

    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='ciclos',
    )
    fecha_inicio = models.DateField()
    fecha_fin = models.DateField()
    etiqueta = models.CharField(max_length=80)
    salario_ciclo = models.DecimalField(max_digits=14, decimal_places=0, default=Decimal('0'))
    estado = models.CharField(max_length=12, choices=ESTADOS, default=ACTIVO)
    sobrante_transferido = models.DecimalField(
        max_digits=14, decimal_places=0, default=Decimal('0'),
    )
    fecha_cierre = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-fecha_inicio']
        verbose_name = 'Ciclo mensual'
        verbose_name_plural = 'Ciclos mensuales'

    def __str__(self):
        return self.etiqueta

    @classmethod
    def crear_desde_fecha(cls, usuario, fecha, salario, dia_corte, estado=ACTIVO):
        inicio = inicio_ciclo_para_fecha(fecha, dia_corte)
        fin = fin_ciclo(inicio, dia_corte)
        return cls.objects.create(
            usuario=usuario,
            fecha_inicio=inicio,
            fecha_fin=fin,
            etiqueta=etiqueta_ciclo(inicio, fin),
            salario_ciclo=salario,
            estado=estado,
        )

    @classmethod
    def obtener_activo(cls, usuario):
        return cls.objects.filter(usuario=usuario, estado=cls.ACTIVO).first()

    @classmethod
    def obtener_pendiente(cls, usuario):
        return cls.objects.filter(usuario=usuario, estado=cls.PENDIENTE).first()

    def total_ingresos_adicionales(self):
        return self.movimientos.filter(
            tipo=Movimiento.INGRESO_ADICIONAL,
        ).aggregate(t=Sum('monto'))['t'] or Decimal('0')

    def total_inyecciones_ahorro(self):
        return self.movimientos.filter(
            tipo=Movimiento.INYECCION_AHORRO,
        ).aggregate(t=Sum('monto'))['t'] or Decimal('0')

    def total_gastos(self):
        return self.movimientos.filter(
            tipo=Movimiento.GASTO,
        ).aggregate(t=Sum('monto'))['t'] or Decimal('0')

    def total_enviado_ahorro(self):
        return self.movimientos.filter(
            tipo=Movimiento.ENVIO_AHORRO,
        ).aggregate(t=Sum('monto'))['t'] or Decimal('0')

    def total_ingresos(self):
        return self.salario_ciclo + self.total_ingresos_adicionales() + self.total_inyecciones_ahorro()

    def saldo_disponible(self):
        return self.total_ingresos() - self.total_gastos() - self.total_enviado_ahorro()

    def calcular_sobrante(self):
        return max(self.saldo_disponible(), Decimal('0'))

    def gastos_por_categoria(self):
        return list(
            self.movimientos.filter(tipo=Movimiento.GASTO, categoria__isnull=False)
            .values('categoria__nombre', 'categoria__color')
            .annotate(total=Sum('monto'))
            .order_by('-total')
        )


class GastoFijoPlantilla(models.Model):
    MENSUAL = 'mensual'
    BIMENSUAL = 'bimensual'
    TRIMESTRAL = 'trimestral'
    SEMESTRAL = 'semestral'
    ANUAL = 'anual'
    
    FRECUENCIAS = [
        (MENSUAL, 'Cada mes'),
        (BIMENSUAL, 'Cada 2 meses'),
        (TRIMESTRAL, 'Cada 3 meses'),
        (SEMESTRAL, 'Cada 6 meses'),
        (ANUAL, 'Cada año'),
    ]
    
    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='gastos_fijos_plantilla',
    )
    descripcion = models.CharField(max_length=200)
    monto = models.DecimalField(max_digits=14, decimal_places=0)
    categoria = models.ForeignKey(
        Categoria, on_delete=models.PROTECT, related_name='gastos_fijos',
    )
    subcategoria = models.ForeignKey(
        Subcategoria, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='gastos_fijos',
    )
    frecuencia = models.CharField(
        max_length=12, choices=FRECUENCIAS, default=MENSUAL,
        verbose_name='Frecuencia de repetición',
    )
    activa = models.BooleanField(default=True)
    fecha_ultima_aplicacion = models.DateField(
        null=True, blank=True,
        verbose_name='Fecha de última aplicación',
    )

    class Meta:
        ordering = ['descripcion']
        verbose_name = 'Gasto fijo (plantilla)'
        verbose_name_plural = 'Gastos fijos (plantillas)'

    def __str__(self):
        return f'{self.descripcion} ({self.monto}) - {self.get_frecuencia_display()}'


class EventoCalendario(models.Model):
    PAGO = 'pago'
    RECORDATORIO = 'recordatorio'
    CUMPLEANOS = 'cumpleanos'
    OTRO = 'otro'
    
    TIPOS = [
        (PAGO, 'Pago'),
        (RECORDATORIO, 'Recordatorio'),
        (CUMPLEANOS, 'Cumpleaños'),
        (OTRO, 'Otro'),
    ]
    
    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='eventos_calendario',
    )
    titulo = models.CharField(max_length=200)
    descripcion = models.TextField(blank=True)
    fecha = models.DateField()
    tipo = models.CharField(max_length=15, choices=TIPOS, default=OTRO)
    monto = models.DecimalField(
        max_digits=14, decimal_places=0, null=True, blank=True,
        verbose_name='Monto (opcional)',
    )
    repetir_anualmente = models.BooleanField(default=False)
    completado = models.BooleanField(default=False)
    
    class Meta:
        ordering = ['fecha', 'titulo']
        verbose_name = 'Evento de calendario'
        verbose_name_plural = 'Eventos de calendario'
    
    def __str__(self):
        return f'{self.titulo} - {self.fecha}'


class Movimiento(models.Model):
    INGRESO_ADICIONAL = 'ingreso'
    GASTO = 'gasto'
    ENVIO_AHORRO = 'envio_ahorro'
    INYECCION_AHORRO = 'inyeccion'

    TIPOS = [
        (INGRESO_ADICIONAL, 'Ingreso adicional'),
        (GASTO, 'Gasto'),
        (ENVIO_AHORRO, 'Envío a ahorro'),
        (INYECCION_AHORRO, 'Inyección de ahorro'),
    ]

    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='movimientos',
    )
    ciclo = models.ForeignKey(
        CicloMensual, on_delete=models.CASCADE, related_name='movimientos',
    )
    tipo = models.CharField(max_length=20, choices=TIPOS)
    monto = models.DecimalField(max_digits=14, decimal_places=0)
    descripcion = models.CharField(max_length=300)
    categoria = models.ForeignKey(
        Categoria, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='movimientos',
    )
    subcategoria = models.ForeignKey(
        Subcategoria, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='movimientos',
    )
    es_gasto_fijo = models.BooleanField(default=False)
    pagado = models.BooleanField(default=True, verbose_name='Pagado')
    fecha_vencimiento = models.DateField(
        null=True, blank=True, verbose_name='Fecha de vencimiento',
    )
    plantilla_origen = models.ForeignKey(
        GastoFijoPlantilla, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='movimientos_generados',
    )
    fecha_registro = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-fecha_registro']
        verbose_name = 'Movimiento'
        verbose_name_plural = 'Movimientos'

    def __str__(self):
        return f'{self.get_tipo_display()}: {self.descripcion}'


class NotificacionLeida(models.Model):
    """Registra las notificaciones que el usuario ha marcado como leídas o descartadas."""
    usuario = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name='notificaciones_leidas',
    )
    clave = models.CharField(max_length=150, db_index=True)
    fecha_leida = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = 'Notificación leída'
        verbose_name_plural = 'Notificaciones leídas'
        unique_together = [['usuario', 'clave']]

    def __str__(self):
        return f'{self.usuario.username} - {self.clave}'
