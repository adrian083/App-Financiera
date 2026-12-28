import json
from datetime import datetime, date, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import JsonResponse, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.db.models import Sum
from django.views.decorators.http import require_POST

try:
    from reportlab.lib.pagesizes import letter
    from reportlab.lib import colors
    from reportlab.lib.units import inch, cm
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer, KeepTogether, HRFlowable
    REPORTLAB_AVAILABLE = True
except ImportError:
    REPORTLAB_AVAILABLE = False

from ahorros.models import FondoAhorro, Inversion, MetaAhorro, MovimientoPatrimonio
from ahorros.services import (
    inversiones_pendientes_cierre,
    inversiones_proximas_vencer,
    registrar_envio_desde_presupuesto,
)
from presupuesto.forms import (
    CategoriaForm,
    CierreCicloForm,
    ConfiguracionForm,
    EnvioAhorroForm,
    GastoFijoPlantillaForm,
    IngresoForm,
    MovimientoForm,
    SubcategoriaForm,
)
from presupuesto.models import (
    Categoria,
    CicloMensual,
    ConfiguracionUsuario,
    EventoCalendario,
    GastoFijoPlantilla,
    Movimiento,
    NotificacionLeida,
    Subcategoria,
    WidgetConfiguracion,
)
from presupuesto.services import (
    asegurar_ciclo_activo,
    cerrar_ciclo,
    confirmar_ciclo_pendiente,
    get_fechas_plazo_confirmacion,
    obtener_ciclo_en_plazo_confirmacion,
    verificar_cierre_pendiente,
)


def _config_ciclo(request):
    config = ConfiguracionUsuario.obtener(request.user)
    ciclo = CicloMensual.obtener_activo(request.user)
    if not ciclo:
        ciclo = CicloMensual.obtener_pendiente(request.user)
    return config, ciclo


@login_required
def dashboard(request):
    user = request.user
    config, ciclo = _config_ciclo(request)

    if not config.configurado:
        return redirect('configuracion_inicial')

    ciclo_pendiente_cierre = verificar_cierre_pendiente(user)
    if ciclo_pendiente_cierre:
        cerrar_ciclo(user, ciclo_pendiente_cierre, config.salario_base)
        messages.info(request, 'Tu ciclo se cerró automáticamente porque pasó el plazo de confirmación.')
        return redirect('confirmar_ciclo')

    ciclo_en_plazo_confirmacion = obtener_ciclo_en_plazo_confirmacion(user)
    if not ciclo and not ciclo_en_plazo_confirmacion:
        ciclo = asegurar_ciclo_activo(user)

    if ciclo and ciclo.estado == CicloMensual.PENDIENTE:
        return redirect('confirmar_ciclo')

    filtro = request.GET.get('filtro', 'todos')
    movimientos_qs = ciclo.movimientos.all() if ciclo else Movimiento.objects.none()
    if filtro == 'gasto':
        movimientos_qs = movimientos_qs.filter(tipo=Movimiento.GASTO)
    elif filtro == 'ingreso':
        movimientos_qs = movimientos_qs.filter(tipo=Movimiento.INGRESO_ADICIONAL)
    elif filtro == 'ahorro':
        movimientos_qs = movimientos_qs.filter(tipo__in=[Movimiento.ENVIO_AHORRO, Movimiento.INYECCION_AHORRO])

    chart_labels, chart_data, chart_colors = [], [], []
    gastos_categoria = ciclo.gastos_por_categoria() if ciclo else []
    for item in gastos_categoria:
        chart_labels.append(item['categoria__nombre'])
        chart_data.append(int(item['total']))
        chart_colors.append(item['categoria__color'])

    # Serie histórica del balance (sobrante por ciclo cerrado + ciclo actual)
    ciclos_cerrados = list(
        CicloMensual.objects.filter(usuario=user, estado=CicloMensual.CERRADO)
        .order_by('fecha_inicio')
    )
    balance_labels, balance_data = [], []
    for c in ciclos_cerrados:
        balance_labels.append(c.fecha_inicio.strftime('%d/%m'))
        balance_data.append(int(c.sobrante_transferido))
    if ciclo:
        balance_labels.append('Actual')
        balance_data.append(int(ciclo.saldo_disponible()))

    # ---- Series por período para el gráfico interactivo (ingresos vs gastos) ----
    # Construimos, para cada ciclo cerrado + el actual, sus ingresos y gastos.
    serie_ciclos = []
    for c in ciclos_cerrados:
        serie_ciclos.append({
            'label': c.fecha_inicio.strftime('%b %Y'),
            'fecha': c.fecha_inicio,
            'ingresos': int(c.total_ingresos()),
            'gastos': int(c.total_gastos()),
        })
    if ciclo:
        serie_ciclos.append({
            'label': 'Actual',
            'fecha': ciclo.fecha_inicio,
            'ingresos': int(ciclo.total_ingresos()),
            'gastos': int(ciclo.total_gastos()),
        })

    def _serie(items):
        return {
            'labels': [i['label'] for i in items],
            'ingresos': [i['ingresos'] for i in items],
            'gastos': [i['gastos'] for i in items],
        }

    periodos_chart = {
        # Mes actual: solo el ciclo activo/último.
        'mes': _serie(serie_ciclos[-1:] if serie_ciclos else []),
        # Últimos 3 meses (últimos 3 ciclos).
        'trimestre': _serie(serie_ciclos[-3:] if serie_ciclos else []),
        # Último año (últimos 12 ciclos).
        'anio': _serie(serie_ciclos[-12:] if serie_ciclos else []),
    }

    fondo = FondoAhorro.obtener(user)
    inv_vencidas = inversiones_pendientes_cierre(user)
    inv_proximas = inversiones_proximas_vencer(user)
    
    # Datos para widgets adicionales
    from ahorros.models import Inversion, MetaAhorro
    from presupuesto.models import GastoFijoPlantilla, EventoCalendario
    from datetime import date, timedelta
    
    inversiones_activas = list(Inversion.objects.filter(usuario=user, estado=Inversion.ACTIVA))
    metas_ahorro = list(MetaAhorro.objects.filter(usuario=user))
    gastos_fijos = GastoFijoPlantilla.objects.filter(usuario=user, activa=True)

    # Sanitizar montos None/corruptos para evitar crashes (Decimal / división) en el template
    from decimal import Decimal as _Decimal
    for inv in inversiones_activas:
        if inv.monto_inicial is None:
            inv.monto_inicial = _Decimal('0')
    for meta in metas_ahorro:
        if meta.saldo_actual is None:
            meta.saldo_actual = _Decimal('0')
        if meta.monto_objetivo is None:
            meta.monto_objetivo = _Decimal('0')
    proximos_eventos = EventoCalendario.objects.filter(
        usuario=user,
        fecha__gte=date.today(),
        fecha__lte=date.today() + timedelta(days=30)
    ).order_by('fecha')[:5]

    ocultar_banner_pago = False
    banner_oculto_hasta = request.session.get('ocultar_banner_pago_hasta')
    if banner_oculto_hasta:
        try:
            ocultar_fecha = date.fromisoformat(banner_oculto_hasta)
        except ValueError:
            ocultar_fecha = None
        if ocultar_fecha and ocultar_fecha >= date.today():
            ocultar_banner_pago = True
        else:
            request.session.pop('ocultar_banner_pago_hasta', None)

    fechas_plazo = None
    if ciclo_en_plazo_confirmacion:
        fechas_plazo = get_fechas_plazo_confirmacion(
            ciclo_en_plazo_confirmacion,
            config.dias_plazo_tolerancia,
        )

    context = {
        'config': config,
        'ciclo': ciclo,
        'ciclo_pendiente_cierre': ciclo_pendiente_cierre,
        'ciclo_en_plazo_confirmacion': ciclo_en_plazo_confirmacion,
        'fechas_plazo_confirmacion': fechas_plazo,
        'ocultar_banner_pago': ocultar_banner_pago,
        'fondo': fondo,
        'inversiones_vencidas': inv_vencidas,
        'inversiones_proximas': inv_proximas,
        'filtro_actual': filtro,
        'chart_labels': json.dumps(chart_labels),
        'chart_data': json.dumps(chart_data),
        'chart_colors': json.dumps(chart_colors),
        'gastos_categoria': gastos_categoria,
        'balance_labels': json.dumps(balance_labels),
        'balance_data': json.dumps(balance_data),
        'periodos_chart': json.dumps(periodos_chart),
        'movimientos_recientes': movimientos_qs[:20],
        'widget_config': WidgetConfiguracion.obtener(user),
        'form_gasto': MovimientoForm(usuario=user),
        'form_ingreso': IngresoForm(),
        'form_ahorro': EnvioAhorroForm(),
        'form_cierre': CierreCicloForm(initial={'nuevo_salario': config.salario_base}),
        'mostrar_tutorial': not config.ha_visto_tutorial,
        # Datos para widgets
        'inversiones_activas': inversiones_activas,
        'metas_ahorro': metas_ahorro,
        'gastos_fijos': gastos_fijos,
        'proximos_eventos': proximos_eventos,
    }
    return render(request, 'presupuesto/dashboard.html', context)


@login_required
def configuracion_inicial(request):
    try:
        config = ConfiguracionUsuario.obtener(request.user)
        if request.method == 'POST':
            form = ConfiguracionForm(request.POST, instance=config)
            if form.is_valid():
                config = form.save(commit=False)
                config.usuario = request.user
                config.configurado = True
                config.save()
                from presupuesto.services import crear_nuevo_ciclo
                crear_nuevo_ciclo(request.user, config.salario_base, config.dia_corte)
                messages.success(request, '¡Configuración guardada! Tu primer ciclo ha iniciado.')
                return redirect('dashboard')
            else:
                messages.error(request, 'Error al guardar configuración. Por favor verifica los datos.')
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f'{field}: {error}')
        else:
            form = ConfiguracionForm(instance=config)
        return render(request, 'presupuesto/configuracion.html', {'form': form})
    except Exception as e:
        messages.error(request, f'Error inesperado al cargar configuración: {str(e)}')
        return redirect('dashboard')


@login_required
def configuracion_editar(request):
    try:
        config = ConfiguracionUsuario.obtener(request.user)
        if request.method == 'POST':
            form = ConfiguracionForm(request.POST, instance=config)
            if form.is_valid():
                form.save()
                messages.success(request, 'Configuración actualizada correctamente.')
                return redirect('dashboard')
            else:
                messages.error(request, 'Error al guardar configuración. Por favor verifica los datos.')
                for field, errors in form.errors.items():
                    for error in errors:
                        messages.error(request, f'{field}: {error}')
        else:
            form = ConfiguracionForm(instance=config)
        return render(request, 'presupuesto/configuracion.html', {'form': form, 'editando': True})
    except Exception as e:
        messages.error(request, f'Error inesperado al cargar configuración: {str(e)}')
        return redirect('dashboard')


@login_required
def perfil(request):
    """Ver y editar el perfil del usuario (nombre, email y avatar)."""
    from presupuesto.forms import PerfilUsuarioForm, PerfilAvatarForm

    config = ConfiguracionUsuario.obtener(request.user)

    if request.method == 'POST':
        form_usuario = PerfilUsuarioForm(request.POST, instance=request.user)
        form_avatar = PerfilAvatarForm(request.POST, request.FILES, instance=config)
        if form_usuario.is_valid() and form_avatar.is_valid():
            form_usuario.save()
            form_avatar.save()
            messages.success(request, 'Perfil actualizado correctamente.')
            return redirect('perfil')
        messages.error(request, 'Revisa los datos del formulario.')
    else:
        form_usuario = PerfilUsuarioForm(instance=request.user)
        form_avatar = PerfilAvatarForm(instance=config)

    return render(request, 'presupuesto/perfil.html', {
        'config': config,
        'form_usuario': form_usuario,
        'form_avatar': form_avatar,
        'avatares': ConfiguracionUsuario.avatares_disponibles(),
    })


@login_required
def confirmar_ciclo(request):
    ciclo = CicloMensual.obtener_pendiente(request.user)
    if not ciclo:
        return redirect('dashboard')
    gastos_fijos = ciclo.movimientos.filter(es_gasto_fijo=True)
    if request.method == 'POST':
        for mov in gastos_fijos:
            key = f'monto_{mov.pk}'
            if key in request.POST:
                from core.utils.moneda import parse_cop
                mov.monto = parse_cop(request.POST[key])
                mov.save(update_fields=['monto'])
        confirmar_ciclo_pendiente(ciclo)
        messages.success(request, f'Ciclo "{ciclo.etiqueta}" confirmado y activo.')
        return redirect('dashboard')
    return render(request, 'presupuesto/confirmar_ciclo.html', {
        'ciclo': ciclo,
        'gastos_fijos': gastos_fijos,
    })


@login_required
def ocultar_banner_pago(request):
    request.session['ocultar_banner_pago_hasta'] = (date.today() + timedelta(days=1)).isoformat()
    return redirect('dashboard')


@login_required
@require_POST
@transaction.atomic
def registrar_gasto(request):
    ciclo_id = request.POST.get('ciclo_id')
    ciclo = None
    if ciclo_id:
        ciclo = CicloMensual.objects.filter(pk=ciclo_id, usuario=request.user).first()
    if not ciclo:
        ciclo = CicloMensual.obtener_activo(request.user)
    if not ciclo:
        ciclo = asegurar_ciclo_activo(request.user)

    if not ciclo:
        messages.error(request, 'No hay un ciclo activo para registrar el gasto.')
        return redirect('dashboard')

    form = MovimientoForm(request.POST, usuario=request.user)
    if form.is_valid():
        monto = form.cleaned_data['monto']
        descripcion = form.cleaned_data['descripcion']
        categoria = form.cleaned_data.get('categoria')
        subcategoria = form.cleaned_data.get('subcategoria')
        es_fijo = form.cleaned_data.get('es_gasto_fijo', False)

        mov = Movimiento.objects.create(
            usuario=request.user,
            ciclo=ciclo,
            tipo=Movimiento.GASTO,
            monto=monto,
            descripcion=descripcion,
            categoria=categoria,
            subcategoria=subcategoria,
            es_gasto_fijo=es_fijo,
        )
        if es_fijo:
            if categoria:
                GastoFijoPlantilla.objects.create(
                    usuario=request.user,
                    descripcion=descripcion,
                    monto=monto,
                    categoria=categoria,
                    subcategoria=subcategoria,
                )
                messages.success(request, 'Gasto registrado y guardado como plantilla de gasto fijo.')
            else:
                messages.warning(request, 'Gasto registrado, pero requiere categoría para guardarse como plantilla de gasto fijo.')
        else:
            messages.success(request, 'Gasto registrado correctamente.')
    else:
        for field, errs in form.errors.items():
            for e in errs:
                messages.error(request, f'{field}: {e}')

    next_url = request.POST.get('next')
    if next_url:
        return redirect(next_url)
    return redirect('dashboard')


@login_required
@require_POST
def registrar_envio_ahorro(request):
    ciclo = get_object_or_404(
        CicloMensual, pk=request.POST.get('ciclo_id'),
        usuario=request.user, estado=CicloMensual.ACTIVO,
    )
    form = EnvioAhorroForm(request.POST)
    if form.is_valid():
        mov = Movimiento.objects.create(
            usuario=request.user,
            ciclo=ciclo,
            tipo=Movimiento.ENVIO_AHORRO,
            monto=form.cleaned_data['monto'],
            descripcion=form.cleaned_data['descripcion'],
        )
        registrar_envio_desde_presupuesto(request.user, mov)
        messages.success(request, 'Transferencia a ahorro registrada.')
    else:
        messages.error(request, 'Error al transferir a ahorro.')
    return redirect('dashboard')


@login_required
@require_POST
def registrar_ingreso(request):
    ciclo = get_object_or_404(
        CicloMensual, pk=request.POST.get('ciclo_id'),
        usuario=request.user, estado=CicloMensual.ACTIVO,
    )
    form = IngresoForm(request.POST)
    if form.is_valid():
        Movimiento.objects.create(
            usuario=request.user,
            ciclo=ciclo,
            tipo=Movimiento.INGRESO_ADICIONAL,
            monto=form.cleaned_data['monto'],
            descripcion=form.cleaned_data['descripcion'],
        )
        messages.success(request, 'Ingreso adicional registrado.')
    else:
        messages.error(request, 'Error al registrar ingreso.')
    return redirect('dashboard')


@login_required
@require_POST
@transaction.atomic
def cerrar_ciclo_view(request):
    ciclo = get_object_or_404(
        CicloMensual, pk=request.POST.get('ciclo_id'),
        usuario=request.user, estado=CicloMensual.ACTIVO,
    )
    form = CierreCicloForm(request.POST)
    if form.is_valid():
        nuevo = cerrar_ciclo(request.user, ciclo, form.cleaned_data['nuevo_salario'])
        messages.success(request, f'Ciclo cerrado. Revisa los gastos fijos del ciclo "{nuevo.etiqueta}".')
        return redirect('confirmar_ciclo')
    messages.error(request, 'Error al cerrar el ciclo.')
    return redirect('dashboard')


def _obtener_rango_fechas(periodo, fecha_desde_str, fecha_hasta_str):
    """Calcula la tupla (inicio, fin, periodo_normalizado) para filtros temporales."""
    hoy = timezone.now().date()
    periodo = (periodo or 'mes').lower()

    if periodo == 'hoy':
        inicio = hoy
        fin = hoy
    elif periodo == 'semana':
        inicio = hoy - timedelta(days=6)
        fin = hoy
    elif periodo == 'mes':
        inicio = hoy.replace(day=1)
        import calendar
        fin = hoy.replace(day=calendar.monthrange(hoy.year, hoy.month)[1])
    elif periodo == 'trimestre':
        inicio = (hoy - timedelta(days=90)).replace(day=1)
        fin = hoy
    elif periodo == 'anio':
        inicio = date(hoy.year, 1, 1)
        fin = date(hoy.year, 12, 31)
    elif periodo == 'personalizado' or (fecha_desde_str and fecha_hasta_str):
        periodo = 'personalizado'
        try:
            inicio = datetime.strptime(fecha_desde_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            try:
                inicio = datetime.strptime(fecha_desde_str, '%d/%m/%Y').date()
            except Exception:
                inicio = hoy.replace(day=1)
        try:
            fin = datetime.strptime(fecha_hasta_str, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            try:
                fin = datetime.strptime(fecha_hasta_str, '%d/%m/%Y').date()
            except Exception:
                fin = hoy
    else:
        periodo = 'mes'
        inicio = hoy.replace(day=1)
        import calendar
        fin = hoy.replace(day=calendar.monthrange(hoy.year, hoy.month)[1])

    if inicio > fin:
        inicio, fin = fin, inicio

    return inicio, fin, periodo


@login_required
def historico_meses(request):
    """Consulta integral y detallada de movimientos históricos con filtros avanzados."""
    user = request.user
    periodo = request.GET.get('periodo', 'mes')
    fecha_desde = request.GET.get('fecha_desde', '')
    fecha_hasta = request.GET.get('fecha_hasta', '')
    tipo_filtro = request.GET.get('tipo', 'todos')
    categoria_id = request.GET.get('categoria', '')
    query_search = request.GET.get('q', '').strip()

    inicio, fin, periodo = _obtener_rango_fechas(periodo, fecha_desde, fecha_hasta)

    start_dt = timezone.make_aware(datetime.combine(inicio, datetime.min.time()))
    end_dt = timezone.make_aware(datetime.combine(fin, datetime.max.time()))

    # Movimientos base del período
    movimientos_qs = Movimiento.objects.filter(
        usuario=user,
        fecha_registro__range=(start_dt, end_dt),
    ).select_related('categoria', 'subcategoria', 'ciclo').order_by('-fecha_registro')

    # Filtros secundarios aplicados a la lista
    movs_filtrados = movimientos_qs
    if tipo_filtro == 'gasto':
        movs_filtrados = movs_filtrados.filter(tipo=Movimiento.GASTO, es_gasto_fijo=False)
    elif tipo_filtro == 'gasto_fijo':
        movs_filtrados = movs_filtrados.filter(tipo=Movimiento.GASTO, es_gasto_fijo=True)
    elif tipo_filtro == 'ingreso':
        movs_filtrados = movs_filtrados.filter(tipo=Movimiento.INGRESO_ADICIONAL)
    elif tipo_filtro == 'ahorro':
        movs_filtrados = movs_filtrados.filter(tipo__in=[Movimiento.ENVIO_AHORRO, Movimiento.INYECCION_AHORRO])

    if categoria_id and categoria_id.isdigit():
        movs_filtrados = movs_filtrados.filter(categoria_id=int(categoria_id))

    if query_search:
        movs_filtrados = movs_filtrados.filter(descripcion__icontains=query_search)

    # Inversiones en el período
    inversiones_qs = Inversion.objects.filter(
        usuario=user,
        fecha_inicio__lte=fin,
        fecha_vencimiento__gte=inicio,
    )

    # Ciclos cerrados
    ciclos_cerrados = CicloMensual.objects.filter(
        usuario=user, estado=CicloMensual.CERRADO,
    ).order_by('-fecha_inicio')

    # Métricas del período seleccionado (calculadas sobre el período completo)
    total_gastos = movimientos_qs.filter(tipo=Movimiento.GASTO).aggregate(t=Sum('monto'))['t'] or Decimal('0')
    total_gastos_fijos = movimientos_qs.filter(tipo=Movimiento.GASTO, es_gasto_fijo=True).aggregate(t=Sum('monto'))['t'] or Decimal('0')
    total_gastos_normales = total_gastos - total_gastos_fijos
    total_ingresos = movimientos_qs.filter(tipo=Movimiento.INGRESO_ADICIONAL).aggregate(t=Sum('monto'))['t'] or Decimal('0')
    total_ahorros = movimientos_qs.filter(tipo=Movimiento.ENVIO_AHORRO).aggregate(t=Sum('monto'))['t'] or Decimal('0')
    total_inyecciones = movimientos_qs.filter(tipo=Movimiento.INYECCION_AHORRO).aggregate(t=Sum('monto'))['t'] or Decimal('0')

    # Ciclos correspondientes al período
    ciclos_periodo = CicloMensual.objects.filter(
        usuario=user,
        fecha_inicio__lte=fin,
        fecha_fin__gte=inicio,
    )
    total_salarios = sum((c.salario_ciclo for c in ciclos_periodo), Decimal('0'))

    total_entradas = total_salarios + total_ingresos + total_inyecciones
    balance_periodo = total_entradas - total_gastos - total_ahorros

    # Gastos por categoría para el período
    gastos_cat_periodo = list(
        movimientos_qs.filter(tipo=Movimiento.GASTO, categoria__isnull=False)
        .values('categoria__nombre', 'categoria__color')
        .annotate(total=Sum('monto'))
        .order_by('-total')
    )

    categorias = Categoria.objects.filter(usuario=user, activa=True)

    context = {
        'periodo': periodo,
        'fecha_desde': inicio.strftime('%Y-%m-%d'),
        'fecha_hasta': fin.strftime('%Y-%m-%d'),
        'fecha_desde_fmt': inicio.strftime('%d/%m/%Y'),
        'fecha_hasta_fmt': fin.strftime('%d/%m/%Y'),
        'tipo_filtro': tipo_filtro,
        'categoria_id': categoria_id,
        'query_search': query_search,
        'movimientos': movs_filtrados,
        'total_movimientos': movs_filtrados.count(),
        'inversiones': inversiones_qs,
        'ciclos': ciclos_cerrados,
        'total_gastos': total_gastos,
        'total_gastos_fijos': total_gastos_fijos,
        'total_gastos_normales': total_gastos_normales,
        'total_ingresos': total_ingresos,
        'total_salarios': total_salarios,
        'total_ahorros': total_ahorros,
        'total_entradas': total_entradas,
        'balance_periodo': balance_periodo,
        'gastos_cat_periodo': gastos_cat_periodo,
        'categorias': categorias,
    }
    return render(request, 'presupuesto/historico.html', context)


@login_required
def historico_pdf(request):
    """Generar PDF profesional del histórico filtrado por período exacto."""
    if not REPORTLAB_AVAILABLE:
        messages.error(request, 'La librería reportlab no está instalada en el servidor.')
        return redirect('historico_meses')

    user = request.user
    periodo = request.GET.get('periodo', 'mes')
    fecha_desde = request.GET.get('fecha_desde', '')
    fecha_hasta = request.GET.get('fecha_hasta', '')
    tipo_filtro = request.GET.get('tipo', 'todos')
    categoria_id = request.GET.get('categoria', '')

    inicio, fin, periodo = _obtener_rango_fechas(periodo, fecha_desde, fecha_hasta)
    start_dt = timezone.make_aware(datetime.combine(inicio, datetime.min.time()))
    end_dt = timezone.make_aware(datetime.combine(fin, datetime.max.time()))

    # Consultar movimientos en el período
    movimientos_qs = Movimiento.objects.filter(
        usuario=user,
        fecha_registro__range=(start_dt, end_dt),
    ).select_related('categoria', 'subcategoria').order_by('fecha_registro')

    if tipo_filtro == 'gasto':
        movimientos_qs = movimientos_qs.filter(tipo=Movimiento.GASTO, es_gasto_fijo=False)
    elif tipo_filtro == 'gasto_fijo':
        movimientos_qs = movimientos_qs.filter(tipo=Movimiento.GASTO, es_gasto_fijo=True)
    elif tipo_filtro == 'ingreso':
        movimientos_qs = movimientos_qs.filter(tipo=Movimiento.INGRESO_ADICIONAL)
    elif tipo_filtro == 'ahorro':
        movimientos_qs = movimientos_qs.filter(tipo__in=[Movimiento.ENVIO_AHORRO, Movimiento.INYECCION_AHORRO])

    if categoria_id and categoria_id.isdigit():
        movimientos_qs = movimientos_qs.filter(categoria_id=int(categoria_id))

    # Inversiones en el período
    inversiones_qs = Inversion.objects.filter(
        usuario=user,
        fecha_inicio__lte=fin,
        fecha_vencimiento__gte=inicio,
    )

    # Ciclos y salarios
    ciclos_periodo = CicloMensual.objects.filter(
        usuario=user,
        fecha_inicio__lte=fin,
        fecha_fin__gte=inicio,
    )
    total_salarios = sum((c.salario_ciclo for c in ciclos_periodo), Decimal('0'))

    # Cálculos
    total_gastos = sum((m.monto for m in movimientos_qs if m.tipo == Movimiento.GASTO), Decimal('0'))
    total_gastos_fijos = sum((m.monto for m in movimientos_qs if m.tipo == Movimiento.GASTO and m.es_gasto_fijo), Decimal('0'))
    total_ingresos = sum((m.monto for m in movimientos_qs if m.tipo == Movimiento.INGRESO_ADICIONAL), Decimal('0'))
    total_ahorros = sum((m.monto for m in movimientos_qs if m.tipo == Movimiento.ENVIO_AHORRO), Decimal('0'))
    total_entradas = total_salarios + total_ingresos
    balance_periodo = total_entradas - total_gastos - total_ahorros

    # Gastos por categoría
    gastos_por_cat = {}
    for m in movimientos_qs:
        if m.tipo == Movimiento.GASTO:
            cat_nom = m.categoria.nombre if m.categoria else 'Sin categoría'
            gastos_por_cat[cat_nom] = gastos_por_cat.get(cat_nom, Decimal('0')) + m.monto

    response = HttpResponse(content_type='application/pdf')
    filename = f"historico_{user.username}_{inicio.strftime('%Y%m%d')}_{fin.strftime('%Y%m%d')}.pdf"
    response['Content-Disposition'] = f'attachment; filename="{filename}"'

    doc = SimpleDocTemplate(
        response,
        pagesize=letter,
        leftMargin=36,
        rightMargin=36,
        topMargin=36,
        bottomMargin=36,
    )

    elements = []
    styles = getSampleStyleSheet()

    title_style = ParagraphStyle(
        'DocTitle',
        parent=styles['Heading1'],
        fontName='Helvetica-Bold',
        fontSize=18,
        leading=22,
        textColor=colors.HexColor('#0F172A'),
        spaceAfter=4,
    )
    sub_style = ParagraphStyle(
        'DocSub',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=10,
        leading=14,
        textColor=colors.HexColor('#64748B'),
        spaceAfter=15,
    )
    section_style = ParagraphStyle(
        'SectionHeading',
        parent=styles['Heading2'],
        fontName='Helvetica-Bold',
        fontSize=12,
        leading=16,
        textColor=colors.HexColor('#0F172A'),
        spaceBefore=14,
        spaceAfter=8,
    )
    cell_style = ParagraphStyle(
        'CellText',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8.5,
        leading=11,
        textColor=colors.HexColor('#1E293B'),
    )
    cell_bold = ParagraphStyle(
        'CellBold',
        parent=cell_style,
        fontName='Helvetica-Bold',
    )
    kpi_val = ParagraphStyle(
        'KPIVal',
        parent=styles['Normal'],
        fontName='Helvetica-Bold',
        fontSize=12,
        leading=14,
        alignment=1,
    )
    kpi_lbl = ParagraphStyle(
        'KPILbl',
        parent=styles['Normal'],
        fontName='Helvetica',
        fontSize=8,
        leading=10,
        textColor=colors.HexColor('#64748B'),
        alignment=1,
    )

    # 1. Cabecera
    elements.append(Paragraph("FINANZASAPP — REPORTE FINANCIERO", title_style))
    elements.append(Paragraph(
        f"<b>Usuario:</b> {user.first_name or user.username} (@{user.username}) &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"<b>Período:</b> {inicio.strftime('%d/%m/%Y')} al {fin.strftime('%d/%m/%Y')} &nbsp;&nbsp;|&nbsp;&nbsp; "
        f"<b>Generado:</b> {datetime.now().strftime('%d/%m/%Y %H:%M')}",
        sub_style,
    ))

    # 2. Resumen Ejecutivo (KPIs en tabla)
    kpi_data = [
        [
            Paragraph("Total Ingresos", kpi_lbl),
            Paragraph("Total Gastos", kpi_lbl),
            Paragraph("Ahorro Derivado", kpi_lbl),
            Paragraph("Balance del Período", kpi_lbl),
        ],
        [
            Paragraph(f"${total_entradas:,.0f}", ParagraphStyle('G', parent=kpi_val, textColor=colors.HexColor('#10B981'))),
            Paragraph(f"${total_gastos:,.0f}", ParagraphStyle('R', parent=kpi_val, textColor=colors.HexColor('#F43F5E'))),
            Paragraph(f"${total_ahorros:,.0f}", ParagraphStyle('C', parent=kpi_val, textColor=colors.HexColor('#06B6D4'))),
            Paragraph(f"${balance_periodo:,.0f}", ParagraphStyle('B', parent=kpi_val, textColor=colors.HexColor('#10B981') if balance_periodo >= 0 else colors.HexColor('#F43F5E'))),
        ],
    ]
    t_kpi = Table(kpi_data, colWidths=[135, 135, 135, 135])
    t_kpi.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, -1), colors.HexColor('#F8FAFC')),
        ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#E2E8F0')),
        ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
        ('TOPPADDING', (0, 0), (-1, -1), 6),
        ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
    ]))
    elements.append(t_kpi)
    elements.append(Spacer(1, 12))

    # 3. Desglose por Categorías
    if gastos_por_cat:
        elements.append(Paragraph("Desglose de Gastos por Categoría", section_style))
        cat_rows = [[Paragraph("Categoría", cell_bold), Paragraph("Total Gastado", cell_bold), Paragraph("% del Total", cell_bold)]]
        for c_nom, c_tot in sorted(gastos_por_cat.items(), key=lambda x: -x[1]):
            pct = round((c_tot / total_gastos * 100) if total_gastos > 0 else 0, 1)
            cat_rows.append([
                Paragraph(c_nom, cell_style),
                Paragraph(f"${c_tot:,.0f}", cell_style),
                Paragraph(f"{pct}%", cell_style),
            ])
        t_cat = Table(cat_rows, colWidths=[240, 150, 150])
        t_cat.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#10B981')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#E2E8F0')),
            ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
        ]))
        elements.append(t_cat)
        elements.append(Spacer(1, 12))

    # 4. Tabla Detallada de Movimientos
    elements.append(Paragraph(f"Detalle de Movimientos ({movimientos_qs.count()} registros)", section_style))
    if movimientos_qs.exists():
        mov_data = [[
            Paragraph("Fecha", cell_bold),
            Paragraph("Tipo", cell_bold),
            Paragraph("Descripción", cell_bold),
            Paragraph("Categoría / Subcat.", cell_bold),
            Paragraph("Monto", cell_bold),
        ]]
        for m in movimientos_qs:
            fecha_str = m.fecha_registro.strftime('%d/%m/%Y')
            tipo_label = m.get_tipo_display()
            if m.es_gasto_fijo:
                tipo_label += ' (Fijo)'
            cat_str = m.categoria.nombre if m.categoria else '—'
            if m.subcategoria:
                cat_str += f' / {m.subcategoria.nombre}'

            monto_str = f"${m.monto:,.0f}"
            if m.tipo == Movimiento.GASTO:
                monto_color = '#F43F5E'
                monto_str = f"- {monto_str}"
            elif m.tipo == Movimiento.INGRESO_ADICIONAL:
                monto_color = '#10B981'
                monto_str = f"+ {monto_str}"
            else:
                monto_color = '#06B6D4'

            p_monto = Paragraph(monto_str, ParagraphStyle('M', parent=cell_style, fontName='Helvetica-Bold', textColor=colors.HexColor(monto_color)))

            mov_data.append([
                Paragraph(fecha_str, cell_style),
                Paragraph(tipo_label, cell_style),
                Paragraph(m.descripcion, cell_style),
                Paragraph(cat_str, cell_style),
                p_monto,
            ])

        t_mov = Table(mov_data, colWidths=[65, 95, 175, 115, 90])
        t_mov.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#0F172A')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#CBD5E1')),
            ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
        ]))
        elements.append(t_mov)
    else:
        elements.append(Paragraph("No se registraron movimientos en el período seleccionado.", cell_style))

    # 5. Inversiones vigentes en el período
    if inversiones_qs.exists():
        elements.append(Spacer(1, 10))
        elements.append(Paragraph("Inversiones en el Período", section_style))
        inv_data = [[
            Paragraph("Inversión", cell_bold),
            Paragraph("Tipo", cell_bold),
            Paragraph("Monto Inicial", cell_bold),
            Paragraph("Valor Vigente", cell_bold),
            Paragraph("Vencimiento", cell_bold),
            Paragraph("Estado", cell_bold),
        ]]
        for inv in inversiones_qs:
            inv_data.append([
                Paragraph(inv.nombre, cell_style),
                Paragraph(inv.get_tipo_activo_display(), cell_style),
                Paragraph(f"${inv.monto_inicial:,.0f}", cell_style),
                Paragraph(f"${inv.valor_vigente:,.0f}", cell_style),
                Paragraph(inv.fecha_vencimiento.strftime('%d/%m/%Y'), cell_style),
                Paragraph(inv.get_estado_display(), cell_style),
            ])
        t_inv = Table(inv_data, colWidths=[120, 80, 85, 85, 85, 85])
        t_inv.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#06B6D4')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('BOX', (0, 0), (-1, -1), 1, colors.HexColor('#CBD5E1')),
            ('INNERGRID', (0, 0), (-1, -1), 0.5, colors.HexColor('#E2E8F0')),
        ]))
        elements.append(t_inv)

    elements.append(Spacer(1, 15))
    elements.append(HRFlowable(width="100%", thickness=0.5, color=colors.HexColor('#CBD5E1'), spaceBefore=10, spaceAfter=8))
    elements.append(Paragraph("FinanzasApp — Documento generado automáticamente para control financiero personal.", sub_style))

    doc.build(elements)
    return response


@login_required
def detalle_ciclo(request, pk):
    ciclo = get_object_or_404(CicloMensual, pk=pk, usuario=request.user)
    gastos_cat = ciclo.gastos_por_categoria()
    return render(request, 'presupuesto/detalle_ciclo.html', {
        'ciclo': ciclo,
        'movimientos': ciclo.movimientos.all().select_related('categoria', 'subcategoria'),
        'chart_labels': json.dumps([g['categoria__nombre'] for g in gastos_cat]),
        'chart_data': json.dumps([int(g['total']) for g in gastos_cat]),
        'chart_colors': json.dumps([g['categoria__color'] for g in gastos_cat]),
    })


@login_required
def categorias_lista(request):
    categorias = Categoria.objects.filter(usuario=request.user).prefetch_related('subcategorias')
    subcategorias = Subcategoria.objects.filter(usuario=request.user).select_related('categoria')
    config = ConfiguracionUsuario.obtener(request.user)
    return render(request, 'presupuesto/categorias.html', {
        'categorias': categorias,
        'subcategorias': subcategorias,
        'total_categorias': categorias.count(),
        'total_activas': categorias.filter(activa=True).count(),
        'total_subcategorias': subcategorias.count(),
        'config': config,
        'form': CategoriaForm(),
        'form_sub': SubcategoriaForm(usuario=request.user),
    })


@login_required
@require_POST
def categoria_crear(request):
    form = CategoriaForm(request.POST)
    if form.is_valid():
        cat = form.save(commit=False)
        cat.usuario = request.user
        cat.save()
        messages.success(request, f'Categoría "{cat.nombre}" creada correctamente.')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, f'{field}: {error}')
    return redirect('categorias_lista')


@login_required
@require_POST
def categoria_editar(request, pk):
    categoria = get_object_or_404(Categoria, pk=pk, usuario=request.user)
    form = CategoriaForm(request.POST, instance=categoria)
    if form.is_valid():
        form.save()
        messages.success(request, f'Categoría "{categoria.nombre}" actualizada.')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, f'{field}: {error}')
    return redirect('categorias_lista')


@login_required
@require_POST
@transaction.atomic
def categoria_eliminar(request, pk):
    categoria = get_object_or_404(Categoria, pk=pk, usuario=request.user)
    nombre_cat = categoria.nombre
    
    # 1. Gestionar gastos fijos asociados para evitar ProtectedError
    plantillas_asociadas = GastoFijoPlantilla.objects.filter(categoria=categoria, usuario=request.user)
    if plantillas_asociadas.exists():
        # Desactivar o desasociar a una categoría por defecto si existe, o eliminar plantillas fijas vinculadas
        otra_categoria = Categoria.objects.filter(usuario=request.user).exclude(pk=pk).first()
        if otra_categoria:
            plantillas_asociadas.update(categoria=otra_categoria)
            messages.info(request, f'Los gastos fijos asociados se reasignaron a "{otra_categoria.nombre}".')
        else:
            plantillas_asociadas.delete()
            messages.info(request, 'Se eliminaron las plantillas fijas asociadas a esta categoría.')

    # 2. Desvincular de movimientos existentes
    Movimiento.objects.filter(categoria=categoria, usuario=request.user).update(categoria=None, subcategoria=None)

    # 3. Eliminar subcategorías hijas
    categoria.subcategorias.all().delete()

    # 4. Eliminar la categoría
    categoria.delete()
    messages.success(request, f'Categoría "{nombre_cat}" eliminada exitosamente sin afectar otros registros.')
    return redirect('categorias_lista')


@login_required
@require_POST
def subcategoria_crear(request):
    form = SubcategoriaForm(request.POST, usuario=request.user)
    if form.is_valid():
        subcat = form.save(commit=False)
        subcat.usuario = request.user
        subcat.save()
        messages.success(request, f'Subcategoría "{subcat.nombre}" agregada a {subcat.categoria.nombre}.')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, f'{field}: {error}')
    return redirect('categorias_lista')


@login_required
@require_POST
def subcategoria_editar(request, pk):
    subcat = get_object_or_404(Subcategoria, pk=pk, usuario=request.user)
    form = SubcategoriaForm(request.POST, instance=subcat, usuario=request.user)
    if form.is_valid():
        form.save()
        messages.success(request, f'Subcategoría "{subcat.nombre}" actualizada.')
    else:
        for field, errors in form.errors.items():
            for error in errors:
                messages.error(request, f'{field}: {error}')
    return redirect('categorias_lista')


@login_required
@require_POST
def subcategoria_eliminar(request, pk):
    subcat = get_object_or_404(Subcategoria, pk=pk, usuario=request.user)
    nombre = subcat.nombre
    Movimiento.objects.filter(subcategoria=subcat, usuario=request.user).update(subcategoria=None)
    GastoFijoPlantilla.objects.filter(subcategoria=subcat, usuario=request.user).update(subcategoria=None)
    subcat.delete()
    messages.success(request, f'Subcategoría "{nombre}" eliminada.')
    return redirect('categorias_lista')


@login_required
def subcategorias_ajax(request):
    """Devuelve las subcategorías de una categoría en formato JSON para dropdowns dinámicos."""
    categoria_id = request.GET.get('categoria_id')
    if not categoria_id or not categoria_id.isdigit():
        return JsonResponse({'subcategorias': []})
    
    subcats = Subcategoria.objects.filter(
        usuario=request.user,
        categoria_id=int(categoria_id),
        activa=True,
    ).values('id', 'nombre')
    return JsonResponse({'subcategorias': list(subcats)})


@login_required
def gastos_fijos_lista(request):
    """Muestra y gestiona tanto gastos fijos recurrentes (plantillas) como gastos normales del ciclo actual."""
    plantillas = GastoFijoPlantilla.objects.filter(usuario=request.user).select_related('categoria', 'subcategoria')
    activas = plantillas.filter(activa=True)
    total_fijo = activas.aggregate(t=Sum('monto'))['t'] or Decimal('0')

    ciclo = CicloMensual.obtener_activo(request.user)
    gastos_ciclo = (
        Movimiento.objects.filter(usuario=request.user, ciclo=ciclo, tipo=Movimiento.GASTO)
        .select_related('categoria', 'subcategoria')
        .order_by('-fecha_registro')
        if ciclo else Movimiento.objects.none()
    )

    gastos_normales_ciclo = gastos_ciclo.filter(es_gasto_fijo=False)
    gastos_fijos_ciclo = gastos_ciclo.filter(es_gasto_fijo=True)
    total_gastado_ciclo = gastos_ciclo.aggregate(t=Sum('monto'))['t'] or Decimal('0')
    total_normales_monto = gastos_normales_ciclo.aggregate(t=Sum('monto'))['t'] or Decimal('0')

    categorias = Categoria.objects.filter(usuario=request.user, activa=True)

    return render(request, 'presupuesto/gastos_fijos.html', {
        'plantillas': plantillas,
        'total_fijo': total_fijo,
        'total_plantillas': plantillas.count(),
        'total_activas': activas.count(),
        'total_inactivas': plantillas.filter(activa=False).count(),
        'ciclo': ciclo,
        'gastos_ciclo': gastos_ciclo,
        'gastos_normales_ciclo': gastos_normales_ciclo,
        'gastos_fijos_ciclo': gastos_fijos_ciclo,
        'total_gastado_ciclo': total_gastado_ciclo,
        'total_normales_monto': total_normales_monto,
        'form': GastoFijoPlantillaForm(usuario=request.user),
        'form_gasto': MovimientoForm(usuario=request.user),
        'categorias': categorias,
    })


@login_required
@require_POST
def gasto_fijo_crear(request):
    try:
        form = GastoFijoPlantillaForm(request.POST, usuario=request.user)
        if form.is_valid():
            plantilla = form.save(commit=False)
            plantilla.usuario = request.user
            plantilla.save()

            # Agregar gasto al ciclo actual si existe
            ciclo = CicloMensual.obtener_activo(request.user)
            if ciclo:
                try:
                    Movimiento.objects.create(
                        usuario=request.user,
                        ciclo=ciclo,
                        categoria=plantilla.categoria,
                        subcategoria=plantilla.subcategoria,
                        monto=plantilla.monto,
                        descripcion=plantilla.descripcion,
                        tipo=Movimiento.GASTO,
                        es_gasto_fijo=True,
                        plantilla_origen=plantilla,
                    )
                    messages.success(request, 'Gasto fijo agregado a plantillas y reflejado en el ciclo actual.')
                except Exception as e:
                    messages.error(request, f'Gasto fijo guardado en plantillas pero ocurrió un error al reflejar en el ciclo: {str(e)}')
            else:
                messages.success(request, 'Plantilla de gasto fijo creada exitosamente.')
        else:
            messages.error(request, 'Error al crear gasto fijo. Por favor verifica los datos.')
            for field, errors in form.errors.items():
                for error in errors:
                    messages.error(request, f'{field}: {error}')
    except Exception as e:
        messages.error(request, f'Error inesperado al crear gasto fijo: {str(e)}')
    return redirect('gastos_fijos_lista')


@login_required
@require_POST
def completar_tutorial(request):
    config = ConfiguracionUsuario.obtener(request.user)
    config.ha_visto_tutorial = True
    config.save(update_fields=['ha_visto_tutorial'])
    return JsonResponse({'ok': True})


@login_required
@transaction.atomic
def gasto_fijo_editar(request, pk):
    plantilla = get_object_or_404(GastoFijoPlantilla, pk=pk, usuario=request.user)
    if request.method == 'POST':
        form = GastoFijoPlantillaForm(request.POST, instance=plantilla, usuario=request.user)
        if form.is_valid():
            plantilla = form.save()
            # Sincronizar el/los Movimiento vinculado(s) en el ciclo activo
            ciclo = CicloMensual.obtener_activo(request.user)
            if ciclo:
                Movimiento.objects.filter(
                    ciclo=ciclo,
                    plantilla_origen=plantilla,
                    usuario=request.user,
                ).update(
                    monto=plantilla.monto,
                    descripcion=plantilla.descripcion,
                    categoria=plantilla.categoria,
                    subcategoria=plantilla.subcategoria,
                )
            messages.success(request, 'Gasto fijo actualizado correctamente.')
            return redirect('gastos_fijos_lista')
    else:
        form = GastoFijoPlantillaForm(instance=plantilla, usuario=request.user)
    return render(request, 'presupuesto/gastos_fijos.html', {
        'form': form,
        'editando_id': pk,
        'plantillas': GastoFijoPlantilla.objects.filter(usuario=request.user),
        'total_fijo': GastoFijoPlantilla.objects.filter(usuario=request.user, activa=True).aggregate(t=Sum('monto'))['t'] or Decimal('0'),
        'total_plantillas': GastoFijoPlantilla.objects.filter(usuario=request.user).count(),
        'total_activas': GastoFijoPlantilla.objects.filter(usuario=request.user, activa=True).count(),
        'total_inactivas': GastoFijoPlantilla.objects.filter(usuario=request.user, activa=False).count(),
    })


@login_required
@require_POST
@transaction.atomic
def gasto_fijo_eliminar(request, pk):
    plantilla = get_object_or_404(GastoFijoPlantilla, pk=pk, usuario=request.user)
    ciclo = CicloMensual.obtener_activo(request.user)
    if ciclo:
        Movimiento.objects.filter(
            ciclo=ciclo,
            plantilla_origen=plantilla,
            usuario=request.user,
        ).delete()
    plantilla.delete()
    messages.success(request, 'Gasto fijo eliminado.')
    return redirect('gastos_fijos_lista')


@login_required
@require_POST
def gasto_fijo_toggle_activa(request, pk):
    plantilla = get_object_or_404(GastoFijoPlantilla, pk=pk, usuario=request.user)
    plantilla.activa = not plantilla.activa
    plantilla.save()
    estado = 'activada' if plantilla.activa else 'desactivada'
    messages.success(request, f'Plantilla de gasto fijo {estado}.')
    return redirect('gastos_fijos_lista')


@login_required
@require_POST
def marcar_notificacion_leida(request, notif_id=None):
    """Marca una notificación individual como leída para el usuario."""
    clave = notif_id or request.POST.get('clave')
    if not clave:
        return JsonResponse({'status': 'error', 'ok': False, 'error': 'Clave requerida'}, status=400)
    NotificacionLeida.objects.get_or_create(usuario=request.user, clave=clave)
    return JsonResponse({'status': 'ok', 'ok': True})


@login_required
@require_POST
def marcar_todas_notificaciones_leidas(request):
    """Marca todas las notificaciones activas actuales como leídas."""
    from presupuesto.notificaciones import construir_notificaciones
    notifs = construir_notificaciones(request.user)
    for n in notifs:
        if 'clave' in n:
            NotificacionLeida.objects.get_or_create(usuario=request.user, clave=n['clave'])
    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.POST.get('ajax'):
        return JsonResponse({'ok': True, 'count': 0})
    messages.success(request, 'Todas las notificaciones fueron marcadas como leídas.')
    return redirect(request.POST.get('next', 'dashboard'))


@login_required
def editar_gasto(request, gasto_id):
    movimiento = get_object_or_404(Movimiento, pk=gasto_id, usuario=request.user)
    next_url = request.POST.get('next') or request.GET.get('next') or 'dashboard'
    if request.method == 'POST':
        form = MovimientoForm(request.POST, usuario=request.user)
        if form.is_valid():
            movimiento.descripcion = form.cleaned_data['descripcion']
            movimiento.monto = form.cleaned_data['monto']
            movimiento.categoria = form.cleaned_data.get('categoria')
            movimiento.subcategoria = form.cleaned_data.get('subcategoria')
            movimiento.save(update_fields=['descripcion', 'monto', 'categoria', 'subcategoria'])
            messages.success(request, 'Gasto actualizado.')
            return redirect(next_url)
    else:
        form = MovimientoForm(
            initial={
                'descripcion': movimiento.descripcion,
                'monto': movimiento.monto,
                'categoria': movimiento.categoria,
                'subcategoria': movimiento.subcategoria,
            },
            usuario=request.user,
        )
    return render(request, 'presupuesto/dashboard.html', {
        'form_gasto': form,
        'editando_gasto_id': gasto_id,
        'config': ConfiguracionUsuario.obtener(request.user),
        'ciclo': CicloMensual.obtener_activo(request.user),
    })


@login_required
@require_POST
def eliminar_gasto(request, gasto_id):
    movimiento = get_object_or_404(Movimiento, pk=gasto_id, usuario=request.user)
    if movimiento.tipo != Movimiento.GASTO:
        messages.error(request, 'Solo se pueden eliminar gastos.')
        return redirect('dashboard')
    movimiento.delete()
    messages.success(request, 'Gasto eliminado.')
    return redirect('dashboard')


@login_required
def calendario_view(request):
    import calendar
    from datetime import datetime, date
    
    # Obtener mes y año de query params o usar actual
    year = int(request.GET.get('year', date.today().year))
    month = int(request.GET.get('month', date.today().month))
    
    # Obtener eventos del mes
    primer_dia = date(year, month, 1)
    ultimo_dia = date(year, month, calendar.monthrange(year, month)[1])
    
    eventos = EventoCalendario.objects.filter(
        usuario=request.user,
        fecha__gte=primer_dia,
        fecha__lte=ultimo_dia,
    ).order_by('fecha')
    
    # Crear diccionario de eventos por día
    eventos_por_dia = {}
    for evento in eventos:
        dia = evento.fecha.day
        if dia not in eventos_por_dia:
            eventos_por_dia[dia] = []
        eventos_por_dia[dia].append(evento)
    
    # Crear lista de días con eventos para fácil acceso en template
    dias_con_eventos = list(eventos_por_dia.keys())
    
    # Generar calendario
    cal = calendar.Calendar()
    semanas = cal.monthdayscalendar(year, month)
    
    # Nombres de días en español
    dias_semana = ['Dom', 'Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb']
    meses_es = ['Enero', 'Febrero', 'Marzo', 'Abril', 'Mayo', 'Junio',
                'Julio', 'Agosto', 'Septiembre', 'Octubre', 'Noviembre', 'Diciembre']
    
    # Navegación mes anterior/siguiente
    mes_anterior = month - 1 if month > 1 else 12
    año_anterior = year if month > 1 else year - 1
    mes_siguiente = month + 1 if month < 12 else 1
    año_siguiente = year if month < 12 else year + 1
    
    context = {
        'year': year,
        'month': month,
        'mes_nombre': meses_es[month - 1],
        'semanas': semanas,
        'dias_semana': dias_semana,
        'eventos_por_dia': eventos_por_dia,
        'mes_anterior': mes_anterior,
        'año_anterior': año_anterior,
        'mes_siguiente': mes_siguiente,
        'año_siguiente': año_siguiente,
        'hoy': date.today(),
    }
    return render(request, 'presupuesto/calendario.html', context)


@login_required
@require_POST
def crear_evento_calendario(request):
    from core.utils.moneda import parse_cop
    
    titulo = request.POST.get('titulo')
    fecha = request.POST.get('fecha')
    tipo = request.POST.get('tipo', EventoCalendario.OTRO)
    monto_str = request.POST.get('monto')
    descripcion = request.POST.get('descripcion', '')
    repetir_anualmente = request.POST.get('repetir_anualmente') == 'on'
    
    if not titulo or not fecha:
        messages.error(request, 'El título y la fecha son requeridos.')
        return redirect('calendario')
    
    monto = None
    if monto_str:
        monto = parse_cop(monto_str)
    
    EventoCalendario.objects.create(
        usuario=request.user,
        titulo=titulo,
        descripcion=descripcion,
        fecha=fecha,
        tipo=tipo,
        monto=monto,
        repetir_anualmente=repetir_anualmente,
    )
    
    messages.success(request, 'Evento creado exitosamente.')
    return redirect('calendario')


@login_required
def personalizar_widgets(request):
    widget_config = WidgetConfiguracion.obtener(request.user)
    
    # Todos los widgets disponibles
    widgets_disponibles = [
        {'id': 'saldo_disponible', 'nombre': 'Saldo disponible', 'icono': 'fa-wallet', 'descripcion': 'Monto disponible en el ciclo actual'},
        {'id': 'gastos_categoria', 'nombre': 'Gastos por categoría', 'icono': 'fa-chart-pie', 'descripcion': 'Distribución de gastos por categoría'},
        {'id': 'presupuesto_gastado', 'nombre': 'Presupuesto gastado', 'icono': 'fa-chart-line', 'descripcion': 'Progreso del presupuesto mensual'},
        {'id': 'ahorros_resumen', 'nombre': 'Resumen de ahorros', 'icono': 'fa-piggy-bank', 'descripcion': 'Estado del fondo de ahorros'},
        {'id': 'inversiones_activas', 'nombre': 'Inversiones activas', 'icono': 'fa-chart-bar', 'descripcion': 'Inversiones en curso y ROI'},
        {'id': 'proximos_pagos', 'nombre': 'Próximos pagos', 'icono': 'fa-calendar-check', 'descripcion': 'Eventos del calendario próximos'},
        {'id': 'gastos_fijos_resumen', 'nombre': 'Gastos fijos', 'icono': 'fa-receipt', 'descripcion': 'Resumen de gastos fijos mensuales'},
        {'id': 'metas_ahorro', 'nombre': 'Metas de ahorro', 'icono': 'fa-bullseye', 'descripcion': 'Progreso hacia metas financieras'},
    ]
    
    if request.method == 'POST':
        widgets_seleccionados = request.POST.getlist('widgets')
        widget_config.widgets_activos = widgets_seleccionados
        widget_config.save()
        messages.success(request, 'Widgets actualizados.')
        return redirect('dashboard')
    
    # Usar widgets activos o por defecto
    widgets_activos = widget_config.widgets_activos if widget_config.widgets_activos else widget_config.widgets_por_defecto()
    
    context = {
        'widgets_disponibles': widgets_disponibles,
        'widgets_activos': widgets_activos,
    }
    return render(request, 'presupuesto/personalizar_widgets.html', context)


@login_required
def backup_descargar(request):
    """Descargar backup de todos los datos del usuario en formato JSON."""
    user = request.user
    
    # Recopilar todos los datos
    datos = {
        'backup_fecha': datetime.now().isoformat(),
        'usuario': {
            'username': user.username,
            'email': user.email,
            'first_name': user.first_name,
            'last_name': user.last_name,
            'date_joined': user.date_joined.isoformat(),
        },
        'configuracion': _serialize_configuracion(user),
        'categorias': _serialize_categorias(user),
        'movimientos': _serialize_movimientos(user),
        'ciclos': _serialize_ciclos(user),
        'gastos_fijos': _serialize_gastos_fijos(user),
        'eventos_calendario': _serialize_eventos(user),
        'fondo_ahorro': _serialize_fondo_ahorro(user),
        'inversiones': _serialize_inversiones(user),
        'metas_ahorro': _serialize_metas_ahorro(user),
        'movimientos_patrimonio': _serialize_movimientos_patrimonio(user),
        'widgets_config': _serialize_widgets_config(user),
    }
    
    # Crear respuesta HTTP con archivo JSON
    response = HttpResponse(
        json.dumps(datos, ensure_ascii=False, indent=2),
        content_type='application/json'
    )
    response['Content-Disposition'] = f'attachment; filename="backup_{user.username}_{datetime.now().strftime("%Y%m%d_%H%M%S")}.json"'
    return response


@login_required
def backup_restaurar(request):
    """Restaurar datos desde un archivo JSON de backup."""
    if request.method == 'POST':
        archivo = request.FILES.get('archivo_backup')
        if not archivo:
            messages.error(request, 'Por favor selecciona un archivo de backup.')
            return redirect('backup_gestion')
        
        try:
            datos = json.loads(archivo.read().decode('utf-8'))
        except json.JSONDecodeError:
            messages.error(request, 'El archivo no es un JSON válido.')
            return redirect('backup_gestion')
        
        try:
            with transaction.atomic():
                user = request.user

                # 1. Borrar los datos actuales del usuario (reemplazo completo).
                #    El orden respeta las llaves foráneas (dependientes primero).
                _wipe_datos_usuario(user)

                # 2. Recrear en orden de dependencias, mapeando referencias.
                _restore_configuracion(user, datos.get('configuracion'))

                cat_map = _restore_categorias(user, datos.get('categorias', []))

                ciclo_map = _restore_ciclos(user, datos.get('ciclos', []))

                _restore_gastos_fijos(user, datos.get('gastos_fijos', []), cat_map)

                _restore_movimientos(user, datos.get('movimientos', []), ciclo_map, cat_map)

                _restore_eventos(user, datos.get('eventos_calendario', []))

                fondo = _restore_fondo_ahorro(user, datos.get('fondo_ahorro'))

                inv_map = _restore_inversiones(user, datos.get('inversiones', []))

                _restore_movimientos_patrimonio(
                    user, datos.get('movimientos_patrimonio', []),
                    fondo, inv_map, ciclo_map,
                )

                _restore_metas_ahorro(user, datos.get('metas_ahorro', []))

                _restore_widgets_config(user, datos.get('widgets_config'))

                messages.success(request, 'Backup restaurado exitosamente. Todos tus datos fueron reemplazados con la copia.')
        except Exception as e:
            messages.error(request, f'Error al restaurar backup: {str(e)}')
            return redirect('backup_gestion')
        
        return redirect('dashboard')
    
    return render(request, 'presupuesto/backup_gestion.html')


@login_required
def backup_gestion(request):
    """Página de gestión de backups."""
    return render(request, 'presupuesto/backup_gestion.html')


# Funciones auxiliares para serialización
def _serialize_configuracion(user):
    try:
        config = ConfiguracionUsuario.objects.get(usuario=user)
        return {
            'salario_base': str(config.salario_base),
            'dia_corte': config.dia_corte,
            'dias_plazo_tolerancia': config.dias_plazo_tolerancia,
            'moneda': config.moneda,
            'configurado': config.configurado,
            'ha_visto_tutorial': config.ha_visto_tutorial,
        }
    except ConfiguracionUsuario.DoesNotExist:
        return None


def _serialize_categorias(user):
    # Campos válidos del modelo Categoria: nombre, color, activa, orden
    return list(Categoria.objects.filter(usuario=user).values(
        'nombre', 'color', 'activa', 'orden'
    ))


def _serialize_movimientos(user):
    movimientos = []
    for mov in Movimiento.objects.filter(usuario=user):
        movimientos.append({
            'ciclo_ref': mov.ciclo_id,
            'tipo': mov.tipo,
            'monto': str(mov.monto),
            'descripcion': mov.descripcion,
            'categoria_nombre': mov.categoria.nombre if mov.categoria else None,
            'es_gasto_fijo': mov.es_gasto_fijo,
            'pagado': mov.pagado,
            'fecha_registro': mov.fecha_registro.isoformat(),
            'fecha_vencimiento': mov.fecha_vencimiento.isoformat() if mov.fecha_vencimiento else None,
        })
    return movimientos


def _serialize_ciclos(user):
    ciclos = []
    for ciclo in CicloMensual.objects.filter(usuario=user):
        ciclos.append({
            'ref': ciclo.id,
            'fecha_inicio': ciclo.fecha_inicio.isoformat(),
            'fecha_fin': ciclo.fecha_fin.isoformat(),
            'etiqueta': ciclo.etiqueta,
            'fecha_cierre': ciclo.fecha_cierre.isoformat() if ciclo.fecha_cierre else None,
            'salario_ciclo': str(ciclo.salario_ciclo),
            'estado': ciclo.estado,
            'sobrante_transferido': str(ciclo.sobrante_transferido),
        })
    return ciclos


def _serialize_gastos_fijos(user):
    gastos = []
    for gasto in GastoFijoPlantilla.objects.filter(usuario=user):
        gastos.append({
            'descripcion': gasto.descripcion,
            'monto': str(gasto.monto),
            'categoria_nombre': gasto.categoria.nombre if gasto.categoria else None,
            'frecuencia': gasto.frecuencia,
            'activa': gasto.activa,
            'fecha_ultima_aplicacion': gasto.fecha_ultima_aplicacion.isoformat() if gasto.fecha_ultima_aplicacion else None,
        })
    return gastos


def _serialize_eventos(user):
    eventos = []
    for evento in EventoCalendario.objects.filter(usuario=user):
        eventos.append({
            'titulo': evento.titulo,
            'descripcion': evento.descripcion,
            'fecha': evento.fecha.isoformat(),
            'tipo': evento.tipo,
            'monto': str(evento.monto) if evento.monto else None,
            'repetir_anualmente': evento.repetir_anualmente,
            'completado': evento.completado,
        })
    return eventos


def _serialize_fondo_ahorro(user):
    try:
        fondo = FondoAhorro.objects.get(usuario=user)
        return {
            'saldo_disponible': str(fondo.saldo_disponible),
        }
    except FondoAhorro.DoesNotExist:
        return None


def _serialize_inversiones(user):
    inversiones = []
    for inv in Inversion.objects.filter(usuario=user):
        inversiones.append({
            'ref': inv.id,
            'nombre': inv.nombre,
            'monto_inicial': str(inv.monto_inicial),
            'monto_final': str(inv.monto_final) if inv.monto_final else None,
            'rendimiento_esperado': str(inv.rendimiento_esperado) if inv.rendimiento_esperado else None,
            'tipo_activo': inv.tipo_activo,
            'fecha_inicio': inv.fecha_inicio.isoformat() if inv.fecha_inicio else None,
            'fecha_vencimiento': inv.fecha_vencimiento.isoformat() if inv.fecha_vencimiento else None,
            'fecha_cierre': inv.fecha_cierre.isoformat() if inv.fecha_cierre else None,
            'estado': inv.estado,
            'notas': inv.notas,
        })
    return inversiones


def _serialize_metas_ahorro(user):
    metas = []
    for meta in MetaAhorro.objects.filter(usuario=user):
        metas.append({
            'nombre': meta.nombre,
            'monto_objetivo': str(meta.monto_objetivo),
            'saldo_actual': str(meta.saldo_actual),
            'icono': meta.icono,
            'color': meta.color,
            'fecha_objetivo': meta.fecha_objetivo.isoformat() if meta.fecha_objetivo else None,
            'completada': meta.completada,
        })
    return metas


def _serialize_movimientos_patrimonio(user):
    movimientos = []
    for mov in MovimientoPatrimonio.objects.filter(usuario=user):
        movimientos.append({
            'tipo': mov.tipo,
            'monto': str(mov.monto),
            'descripcion': mov.descripcion,
            'inversion_ref': mov.inversion_id,
            'ciclo_ref': mov.ciclo_id,
            'fecha': mov.fecha.isoformat(),
        })
    return movimientos


def _serialize_widgets_config(user):
    try:
        config = WidgetConfiguracion.objects.get(usuario=user)
        return {
            'widgets_activos': config.widgets_activos,
        }
    except WidgetConfiguracion.DoesNotExist:
        return None


# Funciones auxiliares para restauración
def _wipe_datos_usuario(user):
    """Elimina todos los datos financieros del usuario antes de restaurar.

    Se borra en orden de dependencias (registros dependientes primero) para
    respetar las llaves foráneas.
    """
    # Patrimonio / inversiones (dependen de fondo, inversión y ciclo)
    MovimientoPatrimonio.objects.filter(usuario=user).delete()
    Inversion.objects.filter(usuario=user).delete()
    FondoAhorro.objects.filter(usuario=user).delete()
    # Metas de ahorro (DepositoMeta se borra en cascada)
    MetaAhorro.objects.filter(usuario=user).delete()
    # Movimientos antes que ciclos y categorías
    Movimiento.objects.filter(usuario=user).delete()
    # Gastos fijos antes que categorías (FK PROTECT)
    GastoFijoPlantilla.objects.filter(usuario=user).delete()
    CicloMensual.objects.filter(usuario=user).delete()
    Categoria.objects.filter(usuario=user).delete()
    EventoCalendario.objects.filter(usuario=user).delete()


def _restore_configuracion(user, config_data):
    if not config_data:
        return

    from decimal import Decimal
    config = ConfiguracionUsuario.obtener(user)
    config.salario_base = Decimal(config_data.get('salario_base', '0'))
    config.dia_corte = config_data.get('dia_corte', 30)
    config.dias_plazo_tolerancia = config_data.get('dias_plazo_tolerancia', 3)
    config.moneda = config_data.get('moneda', 'COP')
    config.configurado = config_data.get('configurado', False)
    config.ha_visto_tutorial = config_data.get('ha_visto_tutorial', False)
    config.save()


def _restore_categorias(user, categorias_data):
    """Recrea las categorías y devuelve un mapa nombre -> objeto Categoria.

    Cada categoría se crea dentro de su propio savepoint: si un registro viene
    incompleto o corrupto, se omite sin tumbar toda la restauración.
    """
    cat_map = {}
    for cat_data in categorias_data or []:
        nombre = cat_data.get('nombre')
        if not nombre:
            continue
        try:
            with transaction.atomic():
                categoria = Categoria.objects.create(
                    usuario=user,
                    nombre=nombre,
                    color=cat_data.get('color', '#6366f1'),
                    activa=cat_data.get('activa', True),
                    orden=cat_data.get('orden', 0),
                )
            cat_map[nombre] = categoria
        except Exception:
            continue
    return cat_map


def _restore_ciclos(user, ciclos_data):
    """Recrea los ciclos y devuelve un mapa ref_original -> objeto CicloMensual."""
    from decimal import Decimal
    ciclo_map = {}
    for ciclo_data in ciclos_data or []:
        if not ciclo_data.get('fecha_inicio') or not ciclo_data.get('fecha_fin'):
            continue
        try:
            with transaction.atomic():
                ciclo = CicloMensual.objects.create(
                    usuario=user,
                    fecha_inicio=datetime.fromisoformat(ciclo_data['fecha_inicio']).date(),
                    fecha_fin=datetime.fromisoformat(ciclo_data['fecha_fin']).date(),
                    etiqueta=ciclo_data.get('etiqueta', ''),
                    salario_ciclo=Decimal(ciclo_data.get('salario_ciclo', '0')),
                    estado=ciclo_data.get('estado', CicloMensual.ACTIVO),
                    sobrante_transferido=Decimal(ciclo_data.get('sobrante_transferido', '0')),
                    fecha_cierre=datetime.fromisoformat(ciclo_data['fecha_cierre']) if ciclo_data.get('fecha_cierre') else None,
                )
        except Exception:
            continue
        if ciclo_data.get('ref') is not None:
            ciclo_map[ciclo_data['ref']] = ciclo
    return ciclo_map


def _restore_gastos_fijos(user, gastos_data, cat_map):
    from decimal import Decimal
    for gasto_data in gastos_data or []:
        categoria = cat_map.get(gasto_data.get('categoria_nombre'))
        if categoria is None:
            # La categoría es obligatoria (FK PROTECT); omitir si no existe.
            continue
        try:
            with transaction.atomic():
                GastoFijoPlantilla.objects.create(
                    usuario=user,
                    descripcion=gasto_data.get('descripcion', ''),
                    monto=Decimal(gasto_data.get('monto', '0')),
                    categoria=categoria,
                    frecuencia=gasto_data.get('frecuencia', GastoFijoPlantilla.MENSUAL),
                    activa=gasto_data.get('activa', True),
                    fecha_ultima_aplicacion=datetime.fromisoformat(gasto_data['fecha_ultima_aplicacion']).date() if gasto_data.get('fecha_ultima_aplicacion') else None,
                )
        except Exception:
            continue


def _restore_movimientos(user, movimientos_data, ciclo_map, cat_map):
    from decimal import Decimal
    for mov_data in movimientos_data or []:
        ciclo = ciclo_map.get(mov_data.get('ciclo_ref'))
        if ciclo is None:
            # Sin ciclo válido no se puede crear el movimiento (FK obligatoria).
            continue
        try:
            with transaction.atomic():
                Movimiento.objects.create(
                    usuario=user,
                    ciclo=ciclo,
                    tipo=mov_data.get('tipo', Movimiento.GASTO),
                    monto=Decimal(mov_data.get('monto', '0')),
                    descripcion=mov_data.get('descripcion', ''),
                    categoria=cat_map.get(mov_data.get('categoria_nombre')),
                    es_gasto_fijo=mov_data.get('es_gasto_fijo', False),
                    pagado=mov_data.get('pagado', True),
                    fecha_vencimiento=datetime.fromisoformat(mov_data['fecha_vencimiento']).date() if mov_data.get('fecha_vencimiento') else None,
                    fecha_registro=datetime.fromisoformat(mov_data['fecha_registro']) if mov_data.get('fecha_registro') else timezone.now(),
                )
        except Exception:
            continue


def _restore_eventos(user, eventos_data):
    from decimal import Decimal
    for evento_data in eventos_data or []:
        if not evento_data.get('fecha'):
            continue
        try:
            with transaction.atomic():
                EventoCalendario.objects.create(
                    usuario=user,
                    titulo=evento_data.get('titulo', 'Sin título'),
                    fecha=datetime.fromisoformat(evento_data['fecha']).date(),
                    descripcion=evento_data.get('descripcion', ''),
                    tipo=evento_data.get('tipo', EventoCalendario.OTRO),
                    monto=Decimal(evento_data['monto']) if evento_data.get('monto') else None,
                    repetir_anualmente=evento_data.get('repetir_anualmente', False),
                    completado=evento_data.get('completado', False),
                )
        except Exception:
            continue


def _restore_fondo_ahorro(user, fondo_data):
    """Recrea el fondo de ahorro y devuelve el objeto (necesario para el patrimonio)."""
    from decimal import Decimal
    fondo = FondoAhorro.obtener(user)
    if fondo_data:
        fondo.saldo_disponible = Decimal(fondo_data.get('saldo_disponible', '0'))
        fondo.save()
    return fondo


def _restore_inversiones(user, inversiones_data):
    """Recrea las inversiones y devuelve un mapa ref_original -> objeto Inversion."""
    from decimal import Decimal
    inv_map = {}
    for inv_data in inversiones_data or []:
        if not inv_data.get('nombre'):
            continue
        try:
            with transaction.atomic():
                inv = Inversion.objects.create(
                    usuario=user,
                    nombre=inv_data['nombre'],
                    tipo_activo=inv_data.get('tipo_activo', Inversion.OTRO),
                    rendimiento_esperado=Decimal(inv_data['rendimiento_esperado']) if inv_data.get('rendimiento_esperado') else None,
                    monto_inicial=Decimal(inv_data.get('monto_inicial', '0')),
                    monto_final=Decimal(inv_data['monto_final']) if inv_data.get('monto_final') else None,
                    fecha_inicio=datetime.fromisoformat(inv_data['fecha_inicio']).date() if inv_data.get('fecha_inicio') else timezone.now().date(),
                    fecha_vencimiento=datetime.fromisoformat(inv_data['fecha_vencimiento']).date() if inv_data.get('fecha_vencimiento') else timezone.now().date(),
                    estado=inv_data.get('estado', Inversion.ACTIVA),
                    fecha_cierre=datetime.fromisoformat(inv_data['fecha_cierre']) if inv_data.get('fecha_cierre') else None,
                    notas=inv_data.get('notas', ''),
                )
        except Exception:
            continue
        if inv_data.get('ref') is not None:
            inv_map[inv_data['ref']] = inv
    return inv_map


def _restore_movimientos_patrimonio(user, movimientos_data, fondo, inv_map, ciclo_map):
    from decimal import Decimal
    for mov_data in movimientos_data or []:
        try:
            with transaction.atomic():
                MovimientoPatrimonio.objects.create(
                    usuario=user,
                    tipo=mov_data.get('tipo', ''),
                    monto=Decimal(mov_data.get('monto', '0')),
                    descripcion=mov_data.get('descripcion', ''),
                    fondo=fondo,
                    inversion=inv_map.get(mov_data.get('inversion_ref')),
                    ciclo=ciclo_map.get(mov_data.get('ciclo_ref')),
                    fecha=datetime.fromisoformat(mov_data['fecha']) if mov_data.get('fecha') else timezone.now(),
                )
        except Exception:
            continue


def _restore_metas_ahorro(user, metas_data):
    from decimal import Decimal
    for meta_data in metas_data or []:
        if not meta_data.get('nombre'):
            continue
        try:
            with transaction.atomic():
                MetaAhorro.objects.create(
                    usuario=user,
                    nombre=meta_data['nombre'],
                    monto_objetivo=Decimal(meta_data.get('monto_objetivo', '0')),
                    saldo_actual=Decimal(meta_data.get('saldo_actual', '0')),
                    icono=meta_data.get('icono', 'fa-piggy-bank'),
                    color=meta_data.get('color', '#10B981'),
                    fecha_objetivo=datetime.fromisoformat(meta_data['fecha_objetivo']).date() if meta_data.get('fecha_objetivo') else None,
                    completada=meta_data.get('completada', False),
                )
        except Exception:
            continue


def _restore_widgets_config(user, widgets_data):
    if not widgets_data:
        return

    config = WidgetConfiguracion.obtener(user)
    config.widgets_activos = widgets_data.get('widgets_activos', [])
    config.save()





@login_required
@require_POST
def comando_voz_interpretar(request):
    """Interpreta texto dictado por voz y devuelve la intención y datos prellenados."""
    from presupuesto.voice import interpretar_comando
    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'mensaje': 'Solicitud inválida.'}, status=400)

    texto = payload.get('texto', '')
    resultado = interpretar_comando(texto, request.user)
    return JsonResponse(resultado)


@login_required
@require_POST
@transaction.atomic
def comando_voz_ejecutar(request):
    """Ejecuta una acción de voz previamente confirmada y/o editada por el usuario."""
    from core.utils.moneda import parse_cop
    from presupuesto.notificaciones import construir_notificaciones

    try:
        payload = json.loads(request.body.decode('utf-8') or '{}')
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({'ok': False, 'mensaje': 'Datos inválidos.'}, status=400)

    accion = payload.get('accion', '')

    if accion in ('registrar_gasto', 'registrar_ingreso', 'registrar_ahorro'):
        monto = parse_cop(str(payload.get('monto', '0')))
        descripcion = (payload.get('descripcion') or '').strip()
        if not monto or monto <= 0:
            return JsonResponse({'ok': False, 'mensaje': 'El monto debe ser mayor a 0.'}, status=400)
        if not descripcion:
            return JsonResponse({'ok': False, 'mensaje': 'Ingresa una descripción válida.'}, status=400)

        ciclo = CicloMensual.obtener_activo(request.user) or asegurar_ciclo_activo(request.user)
        if not ciclo:
            return JsonResponse({'ok': False, 'mensaje': 'No hay un ciclo activo para registrar el movimiento.'}, status=400)

        if accion == 'registrar_gasto':
            cat = None
            subcat = None
            cat_id = payload.get('categoria_id')
            sub_id = payload.get('subcategoria_id')
            if cat_id and str(cat_id).isdigit():
                cat = Categoria.objects.filter(pk=int(cat_id), usuario=request.user).first()
            if sub_id and str(sub_id).isdigit():
                subcat = Subcategoria.objects.filter(pk=int(sub_id), usuario=request.user).first()
                if subcat and not cat:
                    cat = subcat.categoria
            Movimiento.objects.create(
                usuario=request.user,
                ciclo=ciclo,
                tipo=Movimiento.GASTO,
                monto=monto,
                descripcion=descripcion[:300],
                categoria=cat,
                subcategoria=subcat,
            )
            messages.success(request, f'Gasto "{descripcion}" registrado por voz.')
            return JsonResponse({'ok': True, 'mensaje': 'Gasto registrado correctamente.', 'reload': True})

        if accion == 'registrar_ingreso':
            Movimiento.objects.create(
                usuario=request.user,
                ciclo=ciclo,
                tipo=Movimiento.INGRESO_ADICIONAL,
                monto=monto,
                descripcion=descripcion[:300],
            )
            messages.success(request, f'Ingreso "{descripcion}" registrado por voz.')
            return JsonResponse({'ok': True, 'mensaje': 'Ingreso registrado correctamente.', 'reload': True})

        mov = Movimiento.objects.create(
            usuario=request.user,
            ciclo=ciclo,
            tipo=Movimiento.ENVIO_AHORRO,
            monto=monto,
            descripcion=descripcion[:300],
        )
        registrar_envio_desde_presupuesto(request.user, mov)
        messages.success(request, f'Transferencia a ahorro "{descripcion}" registrada por voz.')
        return JsonResponse({'ok': True, 'mensaje': 'Transferencia a ahorro registrada.', 'reload': True})

    if accion == 'toggle_gasto_fijo':
        plantilla_id = payload.get('plantilla_id')
        plantilla = GastoFijoPlantilla.objects.filter(pk=plantilla_id, usuario=request.user).first()
        if not plantilla:
            return JsonResponse({'ok': False, 'mensaje': 'No se encontró la plantilla de gasto fijo.'}, status=404)
        plantilla.activa = bool(payload.get('nuevo_estado', not plantilla.activa))
        plantilla.save(update_fields=['activa'])
        estado = 'activada' if plantilla.activa else 'pausada'
        messages.success(request, f'Plantilla "{plantilla.descripcion}" {estado}.')
        return JsonResponse({'ok': True, 'mensaje': f'Plantilla {estado}.', 'reload': True})

    if accion == 'marcar_notificaciones':
        notifs = construir_notificaciones(request.user)
        for n in notifs:
            if 'clave' in n:
                NotificacionLeida.objects.get_or_create(usuario=request.user, clave=n['clave'])
        messages.success(request, 'Todas las notificaciones fueron marcadas como leídas.')
        return JsonResponse({'ok': True, 'mensaje': 'Notificaciones marcadas como leídas.', 'reload': True})

    return JsonResponse({'ok': False, 'mensaje': 'Acción no soportada.'}, status=400)


@login_required
@require_POST
@transaction.atomic
def limpiar_datos_perfil(request):
    """Elimina toda la información financiera del usuario autenticado manteniendo su cuenta."""
    confirmacion = (request.POST.get('confirmacion') or '').strip().upper()
    password = request.POST.get('password') or ''

    if confirmacion != 'BORRAR':
        messages.error(request, 'Debes escribir exactamente "BORRAR" para confirmar la limpieza de datos.')
        return redirect('perfil')

    if request.user.has_usable_password() and not request.user.check_password(password):
        messages.error(request, 'La contraseña ingresada es incorrecta.')
        return redirect('perfil')

    u = request.user
    Movimiento.objects.filter(usuario=u).delete()
    CicloMensual.objects.filter(usuario=u).delete()
    GastoFijoPlantilla.objects.filter(usuario=u).delete()
    EventoCalendario.objects.filter(usuario=u).delete()
    Subcategoria.objects.filter(usuario=u).delete()
    Categoria.objects.filter(usuario=u).delete()
    NotificacionLeida.objects.filter(usuario=u).delete()

    Inversion.objects.filter(usuario=u).delete()
    MetaAhorro.objects.filter(usuario=u).delete()
    MovimientoPatrimonio.objects.filter(usuario=u).delete()
    FondoAhorro.objects.filter(usuario=u).update(saldo_disponible=Decimal('0'))

    cfg = ConfiguracionUsuario.obtener(u)
    cfg.salario_base = Decimal('0')
    cfg.configurado = False
    cfg.save(update_fields=['salario_base', 'configurado'])

    messages.success(request, 'Todos tus datos financieros fueron eliminados. Puedes empezar desde cero.')
    return redirect('configuracion_inicial')
