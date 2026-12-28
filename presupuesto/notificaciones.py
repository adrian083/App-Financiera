from __future__ import annotations

from datetime import date, timedelta

from core.utils.moneda import formato_cop
from presupuesto.models import (
    CicloMensual,
    ConfiguracionUsuario,
    EventoCalendario,
    Movimiento,
    NotificacionLeida,
)
from ahorros.models import Inversion

# Ventana (en días) para considerar un pago/evento como "próximo".
DIAS_PROXIMO = 7
# Umbral relativo para avisar de saldo bajo (10% de los ingresos del ciclo).
UMBRAL_SALDO_BAJO = 0.10


def _dias_texto(dias: int) -> str:
    if dias < 0:
        n = abs(dias)
        return 'vencido hace 1 día' if n == 1 else f'vencido hace {n} días'
    if dias == 0:
        return 'vence hoy'
    if dias == 1:
        return 'vence mañana'
    return f'vence en {dias} días'


def construir_notificaciones(usuario) -> list[dict]:
    """Devuelve las notificaciones pendientes (no leídas) ordenadas por prioridad para el usuario."""
    hoy = date.today()
    notifs: list[dict] = []

    try:
        config = ConfiguracionUsuario.obtener(usuario)
    except Exception:
        config = None

    if not config or not config.configurado:
        return notifs

    # Obtener claves de notificaciones ya leídas/descartadas por este usuario
    try:
        claves_leidas = set(
            NotificacionLeida.objects.filter(usuario=usuario).values_list('clave', flat=True)
        )
    except Exception:
        claves_leidas = set()

    ciclo = CicloMensual.obtener_activo(usuario)

    # 1) Pagos (movimientos) no pagados con fecha de vencimiento cercana o pasada.
    if ciclo:
        pendientes = (
            Movimiento.objects.filter(
                usuario=usuario,
                ciclo=ciclo,
                tipo=Movimiento.GASTO,
                pagado=False,
                fecha_vencimiento__isnull=False,
            )
            .order_by('fecha_vencimiento')
        )
        for mov in pendientes:
            dias = (mov.fecha_vencimiento - hoy).days
            if dias > DIAS_PROXIMO:
                continue
            clave = f'pago_{mov.pk}_{mov.fecha_vencimiento.isoformat()}'
            if clave in claves_leidas:
                continue
            vencido = dias < 0
            notifs.append({
                'clave': clave,
                'tipo': 'pago',
                'nivel': 'alerta' if vencido else 'aviso',
                'icono': 'fa-file-invoice-dollar',
                'titulo': mov.descripcion,
                'detalle': f'{formato_cop(mov.monto)} · {_dias_texto(dias)}',
                'fecha': mov.fecha_vencimiento,
                'url': '#',
                'orden': dias,
            })

    # 2) Eventos del calendario próximos (pagos / recordatorios sin completar).
    eventos = EventoCalendario.objects.filter(
        usuario=usuario,
        completado=False,
        fecha__gte=hoy,
        fecha__lte=hoy + timedelta(days=DIAS_PROXIMO),
    ).order_by('fecha')
    for ev in eventos:
        clave = f'evento_{ev.pk}_{ev.fecha.isoformat()}'
        if clave in claves_leidas:
            continue
        dias = (ev.fecha - hoy).days
        detalle = _dias_texto(dias)
        if ev.monto:
            detalle = f'{formato_cop(ev.monto)} · {detalle}'
        notifs.append({
            'clave': clave,
            'tipo': 'evento',
            'nivel': 'aviso',
            'icono': 'fa-calendar-day' if ev.tipo == EventoCalendario.PAGO else 'fa-bell',
            'titulo': ev.titulo,
            'detalle': detalle,
            'fecha': ev.fecha,
            'url': '/calendario/',
            'orden': dias,
        })

    # 3) Plazo de confirmación del ciclo (cierre pendiente).
    if ciclo:
        limite = ciclo.fecha_fin + timedelta(days=1 + config.dias_plazo_tolerancia)
        if hoy > ciclo.fecha_fin:
            dias_para_limite = (limite - hoy).days
            clave = f'ciclo_cierre_{ciclo.pk}_{ciclo.fecha_fin.isoformat()}'
            if clave not in claves_leidas:
                notifs.append({
                    'clave': clave,
                    'tipo': 'ciclo',
                    'nivel': 'alerta' if dias_para_limite < 0 else 'aviso',
                    'icono': 'fa-rotate',
                    'titulo': 'Confirma el cierre de tu ciclo',
                    'detalle': (
                        'El plazo de confirmación ya venció'
                        if dias_para_limite < 0
                        else f'Tienes {max(dias_para_limite, 0)} día(s) para confirmar'
                    ),
                    'fecha': limite,
                    'url': '/confirmar-ciclo/',
                    'orden': -1000,  # máxima prioridad
                })

    # 4) Saldo bajo respecto a los ingresos del ciclo.
    if ciclo:
        ingresos = ciclo.total_ingresos()
        saldo = ciclo.saldo_disponible()
        if ingresos > 0 and saldo <= (ingresos * UMBRAL_SALDO_BAJO):
            clave = f'saldo_bajo_{ciclo.pk}_{hoy.isoformat()}'
            if clave not in claves_leidas:
                notifs.append({
                    'clave': clave,
                    'tipo': 'saldo',
                    'nivel': 'alerta' if saldo <= 0 else 'aviso',
                    'icono': 'fa-wallet',
                    'titulo': 'Saldo disponible bajo',
                    'detalle': f'Te queda {formato_cop(saldo)} este ciclo',
                    'fecha': hoy,
                    'url': '/',
                    'orden': -500,
                })

    # 5) Inversiones vencidas o próximas a vencer
    inversiones_abiertas = Inversion.objects.filter(
        usuario=usuario,
        estado__in=[Inversion.ACTIVA, Inversion.EN_CURSO, Inversion.VENCIDA_PENDIENTE],
    )
    for inv in inversiones_abiertas:
        dias_inv = (inv.fecha_vencimiento - hoy).days
        if dias_inv <= 0:
            clave = f'inversion_vencida_{inv.pk}_{inv.fecha_vencimiento.isoformat()}'
            if clave not in claves_leidas:
                notifs.append({
                    'clave': clave,
                    'tipo': 'inversion',
                    'nivel': 'alerta',
                    'icono': 'fa-chart-line',
                    'titulo': f'Inversión por liquidar: {inv.nombre}',
                    'detalle': f'{formato_cop(inv.monto_inicial)} · {_dias_texto(dias_inv)}',
                    'fecha': inv.fecha_vencimiento,
                    'url': '/ahorros/inversiones/',
                    'orden': -700,
                })
        elif dias_inv <= DIAS_PROXIMO:
            clave = f'inversion_proxima_{inv.pk}_{inv.fecha_vencimiento.isoformat()}'
            if clave not in claves_leidas:
                notifs.append({
                    'clave': clave,
                    'tipo': 'inversion',
                    'nivel': 'aviso',
                    'icono': 'fa-clock',
                    'titulo': f'Inversión próxima a vencer: {inv.nombre}',
                    'detalle': f'{formato_cop(inv.monto_inicial)} · {_dias_texto(dias_inv)}',
                    'fecha': inv.fecha_vencimiento,
                    'url': '/ahorros/inversiones/',
                    'orden': dias_inv,
                })

    # Ordenar: primero lo más urgente (orden menor), luego por fecha.
    notifs.sort(key=lambda n: (n['orden'], n['fecha']))
    return notifs
