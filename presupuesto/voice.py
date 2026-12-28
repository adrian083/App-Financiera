from __future__ import annotations

import re
import unicodedata
from decimal import Decimal, InvalidOperation

from django.urls import reverse

from core.utils.moneda import formato_cop
from presupuesto.models import (
    Categoria,
    CicloMensual,
    GastoFijoPlantilla,
    Subcategoria,
)
from presupuesto.notificaciones import construir_notificaciones


_NUMEROS_PALABRA = {
    'cero': 0,
    'un': 1,
    'uno': 1,
    'una': 1,
    'dos': 2,
    'tres': 3,
    'cuatro': 4,
    'cinco': 5,
    'seis': 6,
    'siete': 7,
    'ocho': 8,
    'nueve': 9,
    'diez': 10,
    'once': 11,
    'doce': 12,
    'trece': 13,
    'catorce': 14,
    'quince': 15,
    'veinte': 20,
    'veinticinco': 25,
    'treinta': 30,
    'cuarenta': 40,
    'cincuenta': 50,
    'sesenta': 60,
    'setenta': 70,
    'ochenta': 80,
    'noventa': 90,
    'cien': 100,
    'ciento': 100,
    'doscientos': 200,
    'trescientos': 300,
    'cuatrocientos': 400,
    'quinientos': 500,
    'seiscientos': 600,
    'setecientos': 700,
    'ochocientos': 800,
    'novecientos': 900,
}


def _normalizar(texto: str) -> str:
    """Convierte a minúsculas y elimina tildes manteniendo dígitos y espacios."""
    s = unicodedata.normalize('NFKD', (texto or '').strip().lower())
    s = ''.join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r'\s+', ' ', s).strip()


def _extraer_monto(texto_norm: str) -> tuple[Decimal | None, str]:
    """Extrae un monto numérico en COP desde texto dictado y devuelve (monto, texto_sin_monto)."""
    # 1) "X millones" / "un millon y medio" / "2.5 millones"
    m_millon = re.search(
        r'\b(\d+(?:[.,]\d+)?|un|uno|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez)\s+millon(?:es)?(?:\s+y\s+medio)?\b',
        texto_norm,
    )
    if m_millon:
        raw_base = m_millon.group(1)
        base = float(_NUMEROS_PALABRA[raw_base]) if raw_base in _NUMEROS_PALABRA else float(raw_base.replace(',', '.'))
        total = base * 1_000_000
        if 'y medio' in m_millon.group(0):
            total += 500_000
        rest = (texto_norm[:m_millon.start()] + ' ' + texto_norm[m_millon.end():]).strip()
        return Decimal(str(int(round(total)))), rest

    # 2) "50 mil" / "cien mil" / "25k"
    m_mil_num = re.search(r'\b(\d+(?:[.,]\d+)?)\s*(?:mil|k)\b', texto_norm)
    if m_mil_num:
        val = float(m_mil_num.group(1).replace(',', '.')) * 1000
        rest = (texto_norm[:m_mil_num.start()] + ' ' + texto_norm[m_mil_num.end():]).strip()
        return Decimal(str(int(round(val)))), rest

    m_mil_pal = re.search(
        r'\b(un|una|dos|tres|cuatro|cinco|seis|siete|ocho|nueve|diez|quince|veinte|veinticinco|treinta|cuarenta|cincuenta|sesenta|setenta|ochenta|noventa|cien|doscientos|trescientos|cuatrocientos|quinientos)\s+mil\b',
        texto_norm,
    )
    if m_mil_pal:
        val = _NUMEROS_PALABRA[m_mil_pal.group(1)] * 1000
        rest = (texto_norm[:m_mil_pal.start()] + ' ' + texto_norm[m_mil_pal.end():]).strip()
        return Decimal(str(val)), rest

    # 3) Números directos como "$ 25.000", "25000", "1.200.000"
    m_directo = re.search(r'\$?\s*(\d{1,3}(?:[.,]\d{3})+|\d{3,10})\b', texto_norm)
    if m_directo:
        digits = re.sub(r'[^\d]', '', m_directo.group(1))
        try:
            monto = Decimal(digits)
            if monto > 0:
                rest = (texto_norm[:m_directo.start()] + ' ' + texto_norm[m_directo.end():]).strip()
                return monto, rest
        except InvalidOperation:
            pass

    return None, texto_norm


def _limpiar_descripcion(texto: str, palabras_disparador: list[str]) -> str:
    s = texto
    for p in palabras_disparador:
        s = re.sub(rf'\b{re.escape(p)}\b', ' ', s)
    s = re.sub(r'\b(de|en|por|para|el|la|los|las|un|una|pesos|cop|categoria)\b', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip(' .,;:-')
    return s.capitalize() if s else ''


def _detectar_categoria_y_sub(usuario, texto_norm: str):
    """Busca coincidencias de subcategoría o categoría activa en el texto dictado."""
    subcats = Subcategoria.objects.filter(usuario=usuario, activa=True).select_related('categoria')
    for sub in subcats:
        sub_norm = _normalizar(sub.nombre)
        if sub_norm and re.search(rf'\b{re.escape(sub_norm)}\b', texto_norm):
            return sub.categoria, sub

    cats = Categoria.objects.filter(usuario=usuario, activa=True)
    for cat in cats:
        cat_norm = _normalizar(cat.nombre)
        if cat_norm and re.search(rf'\b{re.escape(cat_norm)}\b', texto_norm):
            return cat, None

    return None, None


def interpretar_comando(texto: str, usuario) -> dict:
    """Interpreta un comando dictado en español (es-CO) y devuelve intención y payload."""
    texto_original = (texto or '').strip()
    if not texto_original:
        return {
            'ok': False,
            'accion': 'desconocido',
            'mensaje': 'No se detectó texto. Intenta dictar un comando nuevamente.',
        }

    norm = _normalizar(texto_original)
    categorias_list = list(
        Categoria.objects.filter(usuario=usuario, activa=True).values('id', 'nombre')
    )

    # 1) Modo privacidad (sin cambios en BD)
    if any(k in norm for k in ['ocultar saldo', 'ocultar monto', 'modo privacidad', 'esconder saldo']):
        return {
            'ok': True,
            'accion': 'privacidad',
            'modo': 'ocultar',
            'requiere_confirmacion': False,
            'mensaje': 'Modo privacidad activado.',
        }
    if any(k in norm for k in ['mostrar saldo', 'mostrar monto', 'ver saldo', 'quitar privacidad']):
        return {
            'ok': True,
            'accion': 'privacidad',
            'modo': 'mostrar',
            'requiere_confirmacion': False,
            'mensaje': 'Saldos visibles nuevamente.',
        }

    # 2) Notificaciones (requiere confirmación antes de marcar todas como leídas)
    if 'notificacion' in norm and any(k in norm for k in ['leer', 'leida', 'marcar', 'limpiar']):
        notifs = construir_notificaciones(usuario)
        return {
            'ok': True,
            'accion': 'marcar_notificaciones',
            'requiere_confirmacion': True,
            'cantidad': len(notifs),
            'titulo': 'Marcar notificaciones como leídas',
            'resumen': f'Se marcarán como leídas {len(notifs)} notificación(es) pendiente(s).'
            if notifs else 'No tienes notificaciones pendientes por marcar.',
        }

    # 3) Pausar / activar gasto fijo (requiere confirmación)
    m_toggle = re.match(r'^(?:pausar|desactivar|activar|reanudar)\s+(?:gasto\s+fijo\s+)?(.+)$', norm)
    if m_toggle and any(k in norm for k in ['pausar', 'desactivar', 'activar', 'reanudar']):
        activar = any(k in norm for k in ['activar', 'reanudar'])
        termino = m_toggle.group(1).strip()
        plantilla = (
            GastoFijoPlantilla.objects.filter(usuario=usuario, descripcion__icontains=termino).first()
        )
        if plantilla:
            return {
                'ok': True,
                'accion': 'toggle_gasto_fijo',
                'requiere_confirmacion': True,
                'plantilla_id': plantilla.pk,
                'descripcion': plantilla.descripcion,
                'activa_actual': plantilla.activa,
                'nuevo_estado': activar,
                'titulo': f'{"Activar" if activar else "Pausar"} gasto fijo',
                'resumen': f'Plantilla "{plantilla.descripcion}" ({formato_cop(plantilla.monto)}) pasará a estar {"Activa" if activar else "En pausa"}.',
            }

    # 4) Consulta rápida de saldo / resumen del ciclo (solo lectura)
    if any(k in norm for k in ['cuanto me queda', 'cuanto tengo', 'saldo disponible', 'cuanto he gastado', 'resumen del mes', 'resumen del ciclo']):
        ciclo = CicloMensual.obtener_activo(usuario)
        if not ciclo:
            return {
                'ok': True,
                'accion': 'consultar_saldo',
                'requiere_confirmacion': False,
                'mensaje': 'No tienes un ciclo activo configurado todavía.',
            }
        return {
            'ok': True,
            'accion': 'consultar_saldo',
            'requiere_confirmacion': False,
            'mensaje': (
                f'En tu ciclo {ciclo.etiqueta}: disponible {formato_cop(ciclo.saldo_disponible())}, '
                f'gastos {formato_cop(ciclo.total_gastos())} e ingresos totales {formato_cop(ciclo.total_ingresos())}.'
            ),
        }

    # 5) Navegación directa entre secciones
    destinos = [
        (['inicio', 'dashboard', 'principal'], 'dashboard', 'Dashboard'),
        (['gastos fijos', 'gasto fijo', 'gastos'], 'gastos_fijos_lista', 'Gastos Fijos'),
        (['calendario', 'eventos'], 'calendario', 'Calendario'),
        (['categorias', 'categoria', 'subcategorias'], 'categorias_lista', 'Categorías'),
        (['inversiones', 'inversion', 'portafolio'], 'inversiones_detalle', 'Inversiones'),
        (['metas', 'meta de ahorro'], 'metas_ahorro', 'Metas de Ahorro'),
        (['ahorros', 'ahorro'], 'dashboard_ahorros', 'Ahorros'),
        (['historico', 'historial', 'reporte', 'reportes'], 'historico_meses', 'Histórico'),
        (['configuracion', 'ajustes'], 'configuracion_editar', 'Configuración'),
        (['backup', 'respaldo'], 'backup_gestion', 'Backup'),
    ]
    if any(norm.startswith(p) for p in ['ir a ', 'abrir ', 'ver ', 'mostrar ', 'llevame a ']):
        for keywords, url_name, label in destinos:
            if any(k in norm for k in keywords) and not any(k in norm for k in ['buscar', 'filtrar', 'hoy', 'semana', 'trimestre', 'ano']):
                return {
                    'ok': True,
                    'accion': 'navegar',
                    'requiere_confirmacion': False,
                    'url': reverse(url_name),
                    'mensaje': f'Abriendo {label}...',
                }

    # 6) Búsqueda / filtro rápido en histórico
    if any(k in norm for k in ['buscar', 'filtrar', 'historico', 'historial', 'movimientos']):
        periodo = 'mes'
        if 'hoy' in norm:
            periodo = 'hoy'
        elif 'semana' in norm:
            periodo = 'semana'
        elif 'trimestre' in norm:
            periodo = 'trimestre'
        elif 'ano' in norm:
            periodo = 'anio'
        elif 'todo' in norm:
            periodo = 'todos'

        tipo = 'todos'
        if 'gasto fijo' in norm or 'gastos fijos' in norm:
            tipo = 'gasto_fijo'
        elif 'gasto' in norm:
            tipo = 'gasto'
        elif 'ingreso' in norm:
            tipo = 'ingreso'
        elif 'ahorro' in norm:
            tipo = 'ahorro'

        q = _limpiar_descripcion(
            norm,
            ['buscar', 'filtrar', 'ver', 'mostrar', 'historico', 'historial', 'movimientos', 'gastos', 'gasto', 'ingresos', 'ingreso', 'ahorros', 'ahorro', 'hoy', 'semana', 'mes', 'trimestre', 'ano', 'todo', 'fijos', 'fijo', 'este', 'esta', 'del'],
        )
        url = f"{reverse('historico_meses')}?periodo={periodo}&tipo={tipo}&q={q}"
        return {
            'ok': True,
            'accion': 'consultar_historico',
            'requiere_confirmacion': False,
            'url': url,
            'mensaje': f'Consultando histórico ({periodo})...',
        }

    # 7) Registro financiero: gasto, ingreso o ahorro (requieren confirmación obligatoria)
    monto, resto = _extraer_monto(norm)

    if any(k in norm for k in ['enviar a ahorro', 'transferir a ahorro', 'ahorrar', 'ahorro']):
        desc = _limpiar_descripcion(resto, ['enviar', 'transferir', 'ahorrar', 'ahorro', 'ahorros', 'a', 'mi']) or 'Envío a ahorro por voz'
        return {
            'ok': True,
            'accion': 'registrar_ahorro',
            'requiere_confirmacion': True,
            'monto': int(monto) if monto else 0,
            'descripcion': desc,
            'titulo': 'Confirmar transferencia a ahorro',
        }

    if any(k in norm for k in ['ingreso', 'ingresar', 'recibi', 'me pagaron', 'gano', 'gane', 'cobro', 'cobre']):
        desc = _limpiar_descripcion(resto, ['ingreso', 'ingresar', 'registrar', 'recibi', 'me', 'pagaron', 'gano', 'gane', 'cobro', 'cobre', 'adicional']) or 'Ingreso adicional'
        return {
            'ok': True,
            'accion': 'registrar_ingreso',
            'requiere_confirmacion': True,
            'monto': int(monto) if monto else 0,
            'descripcion': desc,
            'titulo': 'Confirmar ingreso adicional',
        }

    if any(k in norm for k in ['gasto', 'gaste', 'pague', 'compre', 'registrar']) or monto is not None:
        cat, subcat = _detectar_categoria_y_sub(usuario, norm)
        extra_remove = ['gasto', 'gaste', 'pague', 'compre', 'registrar', 'nuevo']
        if cat:
            extra_remove.append(_normalizar(cat.nombre))
        if subcat:
            extra_remove.append(_normalizar(subcat.nombre))
        desc = _limpiar_descripcion(resto, extra_remove) or (subcat.nombre if subcat else (cat.nombre if cat else 'Gasto por voz'))
        return {
            'ok': True,
            'accion': 'registrar_gasto',
            'requiere_confirmacion': True,
            'monto': int(monto) if monto else 0,
            'descripcion': desc,
            'categoria_id': cat.pk if cat else '',
            'categoria_nombre': cat.nombre if cat else '',
            'subcategoria_id': subcat.pk if subcat else '',
            'subcategoria_nombre': subcat.nombre if subcat else '',
            'categorias': categorias_list,
            'titulo': 'Confirmar registro de gasto',
        }

    return {
        'ok': False,
        'accion': 'desconocido',
        'requiere_confirmacion': False,
        'mensaje': (
            'No entendí el comando. Prueba decir: "Gasto de 25 mil en almuerzo", '
            '"Ingreso de 100 mil por asesoría", "Enviar 50 mil a ahorro", '
            '"¿Cuánto me queda disponible?" o "Ir a inversiones".'
        ),
    }
