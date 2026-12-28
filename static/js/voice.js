/**
 * Asistente de Comandos de Voz (Web Speech API, es-CO)
 * Reglas:
 * - No modifica datos sin confirmación previa editable del usuario.
 * - Maneja permisos, navegador sin soporte y errores de red/audio de forma amigable.
 */
(function () {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    let recognition = null;
    let escuchando = false;
    let comandoActual = null;

    function getEl(id) {
        return document.getElementById(id);
    }

    function setEstado(estado, mensaje, esError) {
        const badge = getEl('voz-estado-badge');
        const textoEl = getEl('voz-estado-texto');
        const micBtn = getEl('voz-btn-mic');
        const micIcon = getEl('voz-btn-mic-icon');

        if (badge) {
            badge.classList.toggle('animate-pulse', estado === 'escuchando');
            badge.classList.toggle('bg-fintech-rose/20', estado === 'escuchando' || !!esError);
            badge.classList.toggle('text-fintech-rose', estado === 'escuchando' || !!esError);
            badge.classList.toggle('bg-fintech-cyan/20', estado !== 'escuchando' && !esError);
            badge.classList.toggle('text-fintech-cyan', estado !== 'escuchando' && !esError);
        }

        if (textoEl && mensaje !== undefined) {
            textoEl.textContent = mensaje;
            textoEl.className = 'text-xs font-medium ' + (esError ? 'text-fintech-rose' : 'text-slate-300');
        }

        if (micBtn && micIcon) {
            micBtn.classList.toggle('ring-4', estado === 'escuchando');
            micBtn.classList.toggle('ring-fintech-rose/40', estado === 'escuchando');
            micBtn.classList.toggle('from-fintech-rose', estado === 'escuchando');
            micBtn.classList.toggle('to-rose-500', estado === 'escuchando');
            micBtn.classList.toggle('from-fintech-emerald', estado !== 'escuchando');
            micBtn.classList.toggle('to-fintech-cyan', estado !== 'escuchando');
            micIcon.className = estado === 'escuchando' ? 'fas fa-stop text-xl' : 'fas fa-microphone text-xl';
        }
    }

    function mostrarConfirmacion(data) {
        comandoActual = data;
        const box = getEl('voz-confirmacion-box');
        const titulo = getEl('voz-conf-titulo');
        const camposMov = getEl('voz-conf-campos-mov');
        const resumenTxt = getEl('voz-conf-resumen');
        const inputMonto = getEl('voz-conf-monto');
        const inputDesc = getEl('voz-conf-desc');
        const wrapCat = getEl('voz-conf-cat-wrap');
        const selectCat = getEl('voz-conf-cat');

        if (!box) return;
        box.classList.remove('hidden');
        if (titulo) titulo.textContent = data.titulo || 'Confirmar acción';

        const esMovimiento = ['registrar_gasto', 'registrar_ingreso', 'registrar_ahorro'].includes(data.accion);
        if (camposMov) camposMov.classList.toggle('hidden', !esMovimiento);
        if (resumenTxt) {
            resumenTxt.classList.toggle('hidden', esMovimiento);
            resumenTxt.textContent = data.resumen || '';
        }

        if (esMovimiento) {
            if (inputMonto) {
                inputMonto.value = data.monto > 0 ? (typeof formatCOP === 'function' ? formatCOP(data.monto) : String(data.monto)) : '';
                if (typeof initCOPInputs === 'function') initCOPInputs();
            }
            if (inputDesc) inputDesc.value = data.descripcion || '';

            if (wrapCat && selectCat) {
                const esGasto = data.accion === 'registrar_gasto';
                wrapCat.classList.toggle('hidden', !esGasto);
                if (esGasto) {
                    selectCat.innerHTML = '<option value="">Sin categoría</option>';
                    (data.categorias || []).forEach(c => {
                        const opt = document.createElement('option');
                        opt.value = c.id;
                        opt.textContent = c.nombre;
                        if (String(c.id) === String(data.categoria_id || '')) opt.selected = true;
                        selectCat.appendChild(opt);
                    });
                }
            }
        }
    }

    function ocultarConfirmacion() {
        comandoActual = null;
        const box = getEl('voz-confirmacion-box');
        if (box) box.classList.add('hidden');
    }

    function aplicarPrivacidad(modo) {
        const activo = document.body.classList.contains('modo-privacidad');
        const nuevo = modo === 'ocultar' ? true : (modo === 'mostrar' ? false : !activo);
        document.body.classList.toggle('modo-privacidad', nuevo);
        try { localStorage.setItem('modoPrivacidad', nuevo ? 'true' : 'false'); } catch (e) {}
        document.querySelectorAll('[data-privacy-icon]').forEach(icon => {
            icon.classList.toggle('fa-eye', !nuevo);
            icon.classList.toggle('fa-eye-slash', nuevo);
        });
        document.querySelectorAll('[data-privacy-toggle]').forEach(btn => {
            btn.classList.toggle('text-fintech-cyan', nuevo);
        });
    }

    function interpretarTexto(texto) {
        const clean = (texto || '').trim();
        if (!clean) {
            setEstado('inactivo', 'No se escuchó ningún comando. Intenta de nuevo.', true);
            return;
        }
        setEstado('procesando', 'Interpretando comando...', false);
        ocultarConfirmacion();

        const cfg = window.FINANZAS_VOZ_URLS || {};
        fetch(cfg.interpretar || '/voz/interpretar/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': cfg.csrf || '',
            },
            body: JSON.stringify({ texto: clean }),
        })
        .then(r => r.json())
        .then(data => {
            if (!data.ok) {
                setEstado('inactivo', data.mensaje || 'No entendí el comando.', true);
                return;
            }
            if (!data.requiere_confirmacion) {
                if (data.accion === 'navegar' || data.accion === 'consultar_historico') {
                    setEstado('inactivo', data.mensaje || 'Redirigiendo...', false);
                    setTimeout(() => { window.location.href = data.url; }, 350);
                } else if (data.accion === 'privacidad') {
                    aplicarPrivacidad(data.modo);
                    setEstado('inactivo', data.mensaje, false);
                } else if (data.accion === 'consultar_saldo') {
                    setEstado('inactivo', data.mensaje, false);
                }
                return;
            }
            setEstado('inactivo', 'Revisa los datos y confirma antes de guardar.', false);
            mostrarConfirmacion(data);
        })
        .catch(() => {
            setEstado('inactivo', 'No se pudo procesar el comando de voz. Intenta nuevamente.', true);
        });
    }

    window.confirmarComandoVoz = function () {
        if (!comandoActual) return;
        const cfg = window.FINANZAS_VOZ_URLS || {};
        const btn = getEl('voz-btn-confirmar');
        const originalHtml = btn ? btn.innerHTML : '';

        const payload = Object.assign({}, comandoActual);
        if (['registrar_gasto', 'registrar_ingreso', 'registrar_ahorro'].includes(payload.accion)) {
            const montoEl = getEl('voz-conf-monto');
            const descEl = getEl('voz-conf-desc');
            const catEl = getEl('voz-conf-cat');
            payload.monto = montoEl ? montoEl.value : payload.monto;
            payload.descripcion = descEl ? descEl.value : payload.descripcion;
            if (payload.accion === 'registrar_gasto' && catEl) {
                payload.categoria_id = catEl.value;
            }
        }

        if (btn) {
            const rect = btn.getBoundingClientRect();
            if (rect.width > 0) {
                btn.style.width = rect.width + 'px';
                btn.style.height = rect.height + 'px';
            }
            btn.disabled = true;
            btn.innerHTML = '<i class="fas fa-circle-notch fa-spin"></i>';
        }

        fetch(cfg.ejecutar || '/voz/ejecutar/', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
                'X-CSRFToken': cfg.csrf || '',
            },
            body: JSON.stringify(payload),
        })
        .then(r => r.json())
        .then(res => {
            if (!res.ok) {
                setEstado('inactivo', res.mensaje || 'No se pudo ejecutar la acción.', true);
                if (btn) {
                    btn.disabled = false;
                    btn.style.width = '';
                    btn.style.height = '';
                    btn.innerHTML = originalHtml;
                }
                return;
            }
            setEstado('inactivo', res.mensaje || '¡Listo!', false);
            ocultarConfirmacion();
            if (res.reload) {
                window.location.reload();
            }
        })
        .catch(() => {
            setEstado('inactivo', 'Error de conexión al guardar la acción.', true);
            if (btn) {
                btn.disabled = false;
                btn.style.width = '';
                btn.style.height = '';
                btn.innerHTML = originalHtml;
            }
        });
    };

    window.detenerEscuchaVoz = function () {
        if (recognition && escuchando) {
            try { recognition.stop(); } catch (e) {}
        }
        escuchando = false;
    };

    window.iniciarEscuchaVoz = function () {
        if (escuchando) {
            detenerEscuchaVoz();
            return;
        }
        if (!SpeechRec) {
            setEstado('inactivo', 'Tu navegador no soporta reconocimiento de voz nativo. Puedes escribir el comando abajo.', true);
            return;
        }

        ocultarConfirmacion();
        const inputTexto = getEl('voz-input-texto');
        if (inputTexto) inputTexto.value = '';

        recognition = new SpeechRec();
        recognition.lang = 'es-CO';
        recognition.interimResults = true;
        recognition.maxAlternatives = 1;
        recognition.continuous = false;

        let textoFinal = '';

        recognition.onstart = function () {
            escuchando = true;
            setEstado('escuchando', 'Escuchando... habla claro en español', false);
        };

        recognition.onresult = function (event) {
            let interim = '';
            for (let i = event.resultIndex; i < event.results.length; i++) {
                const tr = event.results[i][0].transcript;
                if (event.results[i].isFinal) {
                    textoFinal += tr + ' ';
                } else {
                    interim += tr;
                }
            }
            if (inputTexto) inputTexto.value = (textoFinal + interim).trim();
        };

        recognition.onerror = function (event) {
            escuchando = false;
            const errMap = {
                'not-allowed': 'Permiso de micrófono denegado. Habilítalo en tu navegador o escribe el comando.',
                'service-not-allowed': 'El servicio de voz no está permitido en este contexto.',
                'no-speech': 'No se detectó voz. Toca el micrófono e intenta nuevamente.',
                'audio-capture': 'No se encontró un micrófono disponible.',
                'network': 'Error de red durante el reconocimiento de voz.',
            };
            setEstado('inactivo', errMap[event.error] || 'Error de reconocimiento de voz.', true);
        };

        recognition.onend = function () {
            escuchando = false;
            const texto = (textoFinal || (inputTexto ? inputTexto.value : '')).trim();
            if (texto) {
                interpretarTexto(texto);
            } else {
                const txtEl = getEl('voz-estado-texto');
                if (txtEl && txtEl.textContent.startsWith('Escuchando')) {
                    setEstado('inactivo', 'Toca el micrófono para dictar un comando.', false);
                }
            }
        };

        try {
            recognition.start();
        } catch (e) {
            escuchando = false;
            setEstado('inactivo', 'No se pudo iniciar el micrófono.', true);
        }
    };

    window.interpretarComandoManual = function () {
        const inputTexto = getEl('voz-input-texto');
        if (inputTexto) interpretarTexto(inputTexto.value);
    };

    window.abrirAsistenteVoz = function () {
        const m = getEl('modal-voz');
        if (!m) return;
        m.classList.remove('hidden');
        ocultarConfirmacion();
        setEstado('inactivo', 'Toca el micrófono para empezar a dictar.', false);
        iniciarEscuchaVoz();
    };

    window.cerrarAsistenteVoz = function () {
        detenerEscuchaVoz();
        ocultarConfirmacion();
        const m = getEl('modal-voz');
        if (m) m.classList.add('hidden');
    };
})();
