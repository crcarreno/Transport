/* ============================================================
   Transporte · Contabilidad
   Helpers de UI: sidebar, autocompletado de rutas, tarifa y
   resumen calculado del formulario de viaje.
   ============================================================ */
(function () {
  'use strict';

  document.addEventListener('DOMContentLoaded', function () {
    initSidebar();
    initTarifaForm();
    initViajeForm();
    initImagenesPreview();
    initPeriodoBalances();
    initDateDefaults();
  });

  /* ---------------- Sidebar móvil y ocultable ---------------- */
  var SIDEBAR_COLLAPSED_KEY = 'transporte.sidebar.collapsed';

  function initSidebar() {
    var sidebar = document.getElementById('sidebar');
    var mobileToggle = document.getElementById('sidebarToggle');
    var backdrop = document.getElementById('sidebarBackdrop');
    var hideToggle = document.getElementById('sidebarHideToggle');
    var showToggle = document.getElementById('sidebarShowToggle');
    var desktopQuery = window.matchMedia('(min-width: 992px)');

    function isDesktop() {
      return desktopQuery.matches;
    }

    function readCollapsed() {
      try {
        return window.localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === '1';
      } catch (error) {
        return false;
      }
    }

    function saveCollapsed(collapsed) {
      try {
        window.localStorage.setItem(SIDEBAR_COLLAPSED_KEY, collapsed ? '1' : '0');
      } catch (error) {
        /* localStorage no disponible: se mantiene solo en memoria */
      }
    }

    var collapsed = readCollapsed();

    function applyState() {
      var effective = collapsed && isDesktop();
      document.body.classList.toggle('sidebar-collapsed', effective);
      if (hideToggle) hideToggle.setAttribute('aria-expanded', String(!effective));
      if (showToggle) showToggle.setAttribute('aria-expanded', String(!effective));
    }

    function setCollapsed(value) {
      collapsed = !!value;
      if (isDesktop()) saveCollapsed(collapsed);
      applyState();
    }

    applyState();

    if (hideToggle) {
      hideToggle.addEventListener('click', function () { setCollapsed(true); });
    }
    if (showToggle) {
      showToggle.addEventListener('click', function () { setCollapsed(false); });
    }

    if (mobileToggle) {
      mobileToggle.addEventListener('click', function () {
        document.body.classList.toggle('sidebar-open');
      });
    }
    if (backdrop) {
      backdrop.addEventListener('click', function () {
        document.body.classList.remove('sidebar-open');
      });
    }
    if (sidebar) {
      sidebar.querySelectorAll('.nav-link').forEach(function (link) {
        link.addEventListener('click', function () {
          if (!isDesktop()) {
            document.body.classList.remove('sidebar-open');
          }
        });
      });
    }

    var onBreakpointChange = function () { applyState(); };
    if (desktopQuery.addEventListener) {
      desktopQuery.addEventListener('change', onBreakpointChange);
    } else if (desktopQuery.addListener) {
      desktopQuery.addListener(onBreakpointChange);
    }
  }

  /* ---------------- Previsualización de imágenes de guía ---------------- */
  function formatBytes(bytes) {
    var n = Number(bytes) || 0;
    if (n >= 1048576) return (n / 1048576).toFixed(1).replace('.', ',') + ' MB';
    if (n >= 1024) return Math.round(n / 1024) + ' KB';
    return n + ' B';
  }

  function initImagenesPreview() {
    var input = document.getElementById('imagenes');
    var preview = document.getElementById('imagenesPreview');
    if (!input || !preview) return;

    var OBJETIVO_BYTES = 1024 * 1024;
    var MAXIMO_BYTES = 10 * 1024 * 1024;

    input.addEventListener('change', function () {
      preview.innerHTML = '';
      var files = Array.prototype.slice.call(input.files || []);
      if (!files.length) return;

      var grandes = 0;
      var excedidos = 0;

      files.forEach(function (file) {
        var item = document.createElement('div');
        item.className = 'imagen-preview-item';

        var info = document.createElement('div');
        info.className = 'min-w-0';

        var name = document.createElement('span');
        name.className = 'imagen-name';
        name.textContent = file.name;
        name.title = file.name;

        var meta = document.createElement('span');
        meta.className = 'text-secondary small d-block';
        meta.textContent = formatBytes(file.size);

        info.appendChild(name);
        info.appendChild(meta);
        item.appendChild(info);

        if (file.size > MAXIMO_BYTES) {
          excedidos += 1;
          var rechazo = document.createElement('span');
          rechazo.className = 'badge text-bg-danger';
          rechazo.textContent = 'Supera 10 MB';
          item.appendChild(rechazo);
        } else if (file.size > OBJETIVO_BYTES) {
          grandes += 1;
          var comprime = document.createElement('span');
          comprime.className = 'badge text-bg-warning';
          comprime.textContent = 'Se comprimirá';
          item.appendChild(comprime);
        }

        preview.appendChild(item);
      });

      if (grandes || excedidos) {
        var aviso = document.createElement('div');
        aviso.className = 'alert alert-warning py-2 px-3 mt-2 mb-0 small';
        aviso.setAttribute('role', 'alert');
        var partes = [];
        if (grandes) {
          partes.push(grandes + ' imagen' + (grandes === 1 ? '' : 'es') +
            ' supera' + (grandes === 1 ? '' : 'n') +
            ' 1 MB y se comprimirá' + (grandes === 1 ? '' : 'n') + ' automáticamente.');
        }
        if (excedidos) {
          partes.push(excedidos + ' archivo' + (excedidos === 1 ? '' : 's') +
            ' supera' + (excedidos === 1 ? '' : 'n') +
            ' 10 MB y será' + (excedidos === 1 ? '' : 'n') +
            ' rechazado' + (excedidos === 1 ? '' : 's') + ' por el servidor.');
        }
        aviso.textContent = partes.join(' ');
        preview.appendChild(aviso);
      }
    });
  }

  /* ---------------- Fechas por defecto ---------------- */
  function initDateDefaults() {
    var today = new Date().toISOString().slice(0, 10);
    document.querySelectorAll('input[type="date"][data-default-today]').forEach(function (input) {
      if (!input.value) input.value = today;
    });
  }

  /* ---------------- Helpers ---------------- */
  function debounce(fn, wait) {
    var timer = null;
    return function () {
      var args = arguments;
      clearTimeout(timer);
      timer = setTimeout(function () {
        fn.apply(null, args);
      }, wait);
    };
  }

  function parseNumber(value) {
    if (value === null || value === undefined) return 0;
    var text = String(value).trim().replace(/\s/g, '').replace('$', '');
    if (!text) return 0;
    // Acepta tanto 1.234,56 como 1234.56
    if (text.indexOf(',') !== -1 && text.indexOf('.') !== -1) {
      if (text.lastIndexOf(',') > text.lastIndexOf('.')) {
        text = text.replace(/\./g, '').replace(',', '.');
      } else {
        text = text.replace(/,/g, '');
      }
    } else if (text.indexOf(',') !== -1) {
      text = text.replace(',', '.');
    }
    var number = parseFloat(text);
    return isNaN(number) ? 0 : number;
  }

  function formatMoney(value) {
    var number = Number(value) || 0;
    return '$' + new Intl.NumberFormat('es-ES', {
      minimumFractionDigits: 2,
      maximumFractionDigits: 2
    }).format(number);
  }

  /* ---------------- Tarifas: selects en cascada por empresa ---------------- */
  function initTarifaForm() {
    var form = document.querySelector('form[data-empresa-select]');
    if (!form || form.dataset.cascadaInit === '1') return;
    form.dataset.cascadaInit = '1';

    var empresa = document.getElementById(form.dataset.empresaSelect);
    var rutaSelect = document.getElementById(form.dataset.rutaSelect);
    var categoriaSelect = document.getElementById(form.dataset.categoriaSelect);
    if (!empresa || !rutaSelect || !categoriaSelect) return;

    var rutasUrl = form.dataset.rutasUrl || '/api/rutas';
    var categoriasUrl = form.dataset.categoriasUrl || '/api/categorias';
    var selectedRuta = form.dataset.selectedRuta || '';
    var selectedCategoria = form.dataset.selectedCategoria || '';

    function setPlaceholder(select, text) {
      select.innerHTML = '';
      var option = document.createElement('option');
      option.value = '';
      option.textContent = text;
      select.appendChild(option);
    }

    function fillRutas(items, selected) {
      rutaSelect.innerHTML = '';
      var placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = 'Seleccione una ruta';
      rutaSelect.appendChild(placeholder);

      (items || []).forEach(function (item) {
        var option = document.createElement('option');
        option.value = item.id;
        option.textContent = item.nombre + (item.codigo ? ' · ' + item.codigo : '');
        rutaSelect.appendChild(option);
      });
      if (selected) rutaSelect.value = String(selected);
    }

    function fillCategorias(items, selected) {
      categoriaSelect.innerHTML = '';
      var placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = 'Seleccione una categoría';
      categoriaSelect.appendChild(placeholder);

      (items || []).forEach(function (item) {
        var option = document.createElement('option');
        option.value = item.id;
        option.textContent = item.codigo + (item.descripcion ? ' - ' + item.descripcion : '');
        categoriaSelect.appendChild(option);
      });
      if (selected) categoriaSelect.value = String(selected);
    }

    function fetchCatalogos(url) {
      return fetch(url.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) { return response.ok ? response.json() : []; })
        .catch(function () { return []; });
    }

    function cargar(selRuta, selCategoria) {
      if (!empresa.value) {
        setPlaceholder(rutaSelect, 'Seleccione una empresa primero');
        setPlaceholder(categoriaSelect, 'Seleccione una empresa primero');
        return;
      }

      var rutasUrlObj = new URL(rutasUrl, window.location.origin);
      rutasUrlObj.searchParams.set('empresa_id', empresa.value);
      var categoriasUrlObj = new URL(categoriasUrl, window.location.origin);
      categoriasUrlObj.searchParams.set('empresa_id', empresa.value);

      fetchCatalogos(rutasUrlObj).then(function (items) {
        fillRutas(items, selRuta);
      });
      fetchCatalogos(categoriasUrlObj).then(function (items) {
        fillCategorias(items, selCategoria);
      });
    }

    empresa.addEventListener('change', function () {
      selectedRuta = '';
      selectedCategoria = '';
      cargar('', '');
    });

    cargar(selectedRuta, selectedCategoria);
  }

  /* ---------------- Formulario de viaje ---------------- */
  function initViajeForm() {
    var form = document.getElementById('viajeForm');
    if (!form) return;

    var empresa = document.getElementById('empresa_id');
    var rutaBuscar = document.getElementById('ruta_buscar');
    var rutaId = document.getElementById('ruta_id');
    var resultados = document.getElementById('ruta_resultados');
    var categoria = document.getElementById('categoria_id');
    var tarifa = document.getElementById('tarifa');
    var destino = document.getElementById('destino_texto');
    var rutasUrl = form.dataset.rutasUrl || '/api/rutas';
    var tarifaUrl = form.dataset.tarifaUrl || '/api/tarifa';
    var categoriasUrl = form.dataset.categoriasUrl || '/api/categorias';
    var selectedCategoria = form.dataset.selectedCategoria || '';
    var lastEmpresa = empresa ? empresa.value : '';
    var activeIndex = -1;
    var currentItems = [];
    var chofer = document.getElementById('chofer_id');
    var pctChofer = document.getElementById('pct_chofer');
    var retencion = document.getElementById('retencion_pct');
    var comision = document.getElementById('comision_pct');
    var editando = form.dataset.editing === '1';
    var manualPct = pctChofer ? pctChofer.value !== '' : false;
    var pctModalEl = document.getElementById('pctMismatchModal');
    var pctModalTexto = document.getElementById('pctMismatchText');

    if (!empresa || !rutaBuscar || !rutaId || !resultados) return;

    function pctDeSelect(select, atributo) {
      if (!select || !select.value) return 0;
      var opcion = select.options[select.selectedIndex];
      return opcion ? parseNumber(opcion.dataset[atributo]) : 0;
    }

    function nombreDeSelect(select) {
      if (!select || !select.value) return '';
      var opcion = select.options[select.selectedIndex];
      return opcion ? opcion.textContent.trim() : '';
    }

    function mostrarAvisoPct(pctEmpresa, pctChoferNum) {
      if (editando || !pctModalEl || !pctModalTexto) return;
      if (pctEmpresa <= 0 || pctChoferNum <= 0) return;
      if (Math.abs(pctEmpresa - pctChoferNum) < 0.001) return;

      var texto = 'La empresa <strong>' + escapeHtml(nombreDeSelect(empresa)) +
        '</strong> paga al chofer el <strong>' + pctEmpresa.toFixed(2) + '%</strong>. ' +
        'El chofer tiene configurado <strong>' + pctChoferNum.toFixed(2) + '%</strong>. ';
      if (manualPct) {
        var manual = pctChofer ? parseNumber(pctChofer.value) : 0;
        texto += 'Tu valor manual es <strong>' + manual.toFixed(2) + '%</strong>, ' +
          'por lo que se usará ese valor (la asignación manual tiene prioridad).';
      } else {
        texto += 'Se aplicará el <strong>' + pctEmpresa.toFixed(2) + '%</strong> ' +
          'de la empresa por prioridad.';
      }
      pctModalTexto.innerHTML = texto;
      if (window.bootstrap && window.bootstrap.Modal) {
        window.bootstrap.Modal.getOrCreateInstance(pctModalEl).show();
      }
    }

    function aplicarPctPorDefecto(mostrar) {
      if (!pctChofer) return;
      var pctEmpresa = pctDeSelect(empresa, 'pctChofer');
      var pctConductor = pctDeSelect(chofer, 'pctConductor');

      if (!manualPct) {
        if (pctEmpresa > 0) {
          pctChofer.value = pctEmpresa.toFixed(2);
        } else if (pctConductor > 0) {
          pctChofer.value = pctConductor.toFixed(2);
        }
      }
      recalcular();
      if (mostrar) mostrarAvisoPct(pctEmpresa, pctConductor);
    }

    function clearResults() {
      resultados.innerHTML = '';
      resultados.classList.remove('show');
      activeIndex = -1;
      currentItems = [];
    }

    function renderResults(items) {
      currentItems = items || [];
      resultados.innerHTML = '';
      activeIndex = -1;

      if (!currentItems.length) {
        resultados.innerHTML = '<div class="autocomplete-empty">Sin rutas con tarifa para esta empresa.</div>';
        resultados.classList.add('show');
        return;
      }

      currentItems.forEach(function (item, index) {
        var div = document.createElement('div');
        div.className = 'autocomplete-item';
        div.setAttribute('role', 'option');
        div.dataset.index = String(index);

        var valor = item.valor !== null && item.valor !== undefined
          ? formatMoney(item.valor)
          : 'sin tarifa';
        var meta = [item.codigo, item.tipo_ruta, valor].filter(Boolean).join(' · ');

        div.innerHTML =
          '<div class="ruta-name">' + escapeHtml(item.nombre || '') + '</div>' +
          '<div class="ruta-meta">' + escapeHtml(meta) + '</div>';

        div.addEventListener('mousedown', function (event) {
          event.preventDefault();
          seleccionarRuta(item);
        });
        resultados.appendChild(div);
      });

      resultados.classList.add('show');
    }

    function seleccionarRuta(item) {
      rutaId.value = item.id;
      rutaBuscar.value = item.nombre || '';
      if (destino && !destino.value && (item.descripcion || item.nombre)) {
        destino.value = item.descripcion || item.nombre;
      }
      clearResults();
      actualizarTarifa();
      recalcular();
    }

    function buscarRutas() {
      if (!empresa.value) {
        clearResults();
        return;
      }
      var url = new URL(rutasUrl, window.location.origin);
      url.searchParams.set('empresa_id', empresa.value);
      var q = rutaBuscar.value.trim();
      if (q) url.searchParams.set('q', q);

      fetch(url.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) { return response.ok ? response.json() : []; })
        .then(renderResults)
        .catch(function () { clearResults(); });
    }

    function actualizarTarifa() {
      if (!empresa.value || !rutaId.value || !categoria || !categoria.value || !tarifa) {
        return;
      }
      var url = new URL(tarifaUrl, window.location.origin);
      url.searchParams.set('empresa_id', empresa.value);
      url.searchParams.set('ruta_id', rutaId.value);
      url.searchParams.set('categoria_id', categoria.value);

      fetch(url.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) { return response.ok ? response.json() : null; })
        .then(function (data) {
          if (data && data.valor !== null && data.valor !== undefined) {
            tarifa.value = Number(data.valor).toFixed(2);
            recalcular();
          }
        })
        .catch(function () { /* silencioso: la tarifa sigue siendo editable */ });
    }

    function fillCategorias(items, selected) {
      if (!categoria) return;
      categoria.innerHTML = '';
      var placeholder = document.createElement('option');
      placeholder.value = '';
      placeholder.textContent = 'Sin categoría';
      categoria.appendChild(placeholder);

      (items || []).forEach(function (item) {
        var option = document.createElement('option');
        option.value = item.id;
        option.textContent = item.codigo + (item.descripcion ? ' - ' + item.descripcion : '');
        categoria.appendChild(option);
      });
      if (selected) categoria.value = String(selected);
    }

    function cargarCategorias(selected) {
      if (!categoria) return;
      if (!empresa.value) {
        fillCategorias([], '');
        return;
      }
      var url = new URL(categoriasUrl, window.location.origin);
      url.searchParams.set('empresa_id', empresa.value);

      fetch(url.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) { return response.ok ? response.json() : []; })
        .then(function (items) { fillCategorias(items, selected); })
        .catch(function () { fillCategorias([], ''); });
    }

    function aplicarDescuentosPorDefecto() {
      if (!empresa || !empresa.value) return;
      var opcion = empresa.options[empresa.selectedIndex];
      if (!opcion) return;
      if (retencion) retencion.value = Number(opcion.dataset.retencion || 0).toFixed(2);
      if (comision) comision.value = Number(opcion.dataset.comision || 0).toFixed(2);
    }

    function recalcular() {
      var totalTarifa = parseNumber(tarifa ? tarifa.value : 0);
      var pctChofer = parseNumber(document.getElementById('pct_chofer').value);
      var pctCia = parseNumber(document.getElementById('pct_cia').value);
      var pctRetencion = parseNumber(retencion ? retencion.value : 0);
      var pctComision = parseNumber(comision ? comision.value : 0);
      var valorChofer = totalTarifa * pctChofer / 100;
      var montoRetencion = totalTarifa * pctRetencion / 100;
      var montoComision = totalTarifa * pctComision / 100;
      var estiva = ['estiva_chofer', 'estiba_ayudante']
        .reduce(function (total, id) {
          var el = document.getElementById(id);
          return total + parseNumber(el ? el.value : 0);
        }, 0);
      var neto = totalTarifa + estiva - montoRetencion - montoComision;

      var costos = ['peaje', 'viatico', 'otros_gastos']
        .reduce(function (total, id) {
          var el = document.getElementById(id);
          return total + parseNumber(el ? el.value : 0);
        }, valorChofer);

      var utilidad = totalTarifa - costos - montoComision - montoRetencion;

      setText('calc_tarifa', formatMoney(totalTarifa));
      setText('calc_retencion', formatMoney(montoRetencion));
      setText('calc_comision', formatMoney(montoComision));
      setText('calc_retencion_resumen', formatMoney(montoRetencion));
      setText('calc_comision_resumen', formatMoney(montoComision));
      setText('calc_neto', formatMoney(neto));
      setText('calc_estiva', formatMoney(estiva));
      setText('calc_valor_chofer', formatMoney(valorChofer));
      setText('calc_costos', formatMoney(costos));
      setText('calc_utilidad', formatMoney(utilidad));
      var utilidadEl = document.getElementById('calc_utilidad');
      if (utilidadEl) {
        utilidadEl.classList.toggle('text-money-neg', utilidad < 0);
        utilidadEl.classList.toggle('text-money-pos', utilidad >= 0);
      }
      var netoEl = document.getElementById('calc_neto');
      if (netoEl) {
        netoEl.classList.toggle('text-money-neg', neto < 0);
      }
      if (pctCia || pctChofer) {
        setText('calc_pct_cia', pctCia ? pctCia + ' %' : '-');
      }
    }

    function setText(id, text) {
      var el = document.getElementById(id);
      if (el) el.textContent = text;
    }

    var buscarRutasDebounced = debounce(buscarRutas, 250);
    rutaBuscar.addEventListener('input', function () {
      rutaId.value = '';
      buscarRutasDebounced();
    });
    rutaBuscar.addEventListener('focus', function () {
      if (empresa.value) buscarRutas();
    });
    rutaBuscar.addEventListener('keydown', function (event) {
      var items = resultados.querySelectorAll('.autocomplete-item');
      if (!items.length) return;
      if (event.key === 'ArrowDown') {
        event.preventDefault();
        activeIndex = (activeIndex + 1) % items.length;
      } else if (event.key === 'ArrowUp') {
        event.preventDefault();
        activeIndex = (activeIndex - 1 + items.length) % items.length;
      } else if (event.key === 'Enter') {
        if (activeIndex >= 0) {
          event.preventDefault();
          seleccionarRuta(currentItems[activeIndex]);
        }
        return;
      } else if (event.key === 'Escape') {
        clearResults();
        return;
      } else {
        return;
      }
      items.forEach(function (item, index) {
        item.classList.toggle('active', index === activeIndex);
      });
    });

    empresa.addEventListener('change', function () {
      var cambioEmpresa = empresa.value !== lastEmpresa;
      lastEmpresa = empresa.value;

      if (cambioEmpresa) {
        rutaId.value = '';
        rutaBuscar.value = '';
        clearResults();
        if (tarifa) tarifa.value = '';
      }

      cargarCategorias('');
      if (cambioEmpresa) aplicarDescuentosPorDefecto();
      recalcular();
      if (empresa.value) buscarRutas();
      aplicarPctPorDefecto(true);
    });

    if (categoria) {
      categoria.addEventListener('change', function () {
        actualizarTarifa();
        recalcular();
      });
    }

    document.addEventListener('click', function (event) {
      if (!resultados.contains(event.target) && event.target !== rutaBuscar) {
        clearResults();
      }
    });

    ['tarifa', 'pct_chofer', 'pct_cia', 'retencion_pct', 'comision_pct',
      'peaje', 'viatico', 'otros_gastos', 'estiva_chofer', 'estiba_ayudante'].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) el.addEventListener('input', recalcular);
    });

    if (pctChofer) {
      pctChofer.addEventListener('input', function () { manualPct = true; });
    }
    if (chofer) {
      chofer.addEventListener('change', function () { aplicarPctPorDefecto(true); });
    }

    /* ---------------- Aviso de viático duplicado ---------------- */
    var fechaEl = document.getElementById('fecha');
    var viaticoEl = document.getElementById('viatico');
    var viaticoDiaUrl = form.dataset.viaticoDiaUrl || '/api/viatico-dia';
    var viajeId = form.dataset.viajeId || '';
    var viaticoAlerta = document.getElementById('viaticoDiaAlerta');
    var viaticoModalEl = document.getElementById('viaticoConfirmModal');
    var viaticoConfirmTexto = document.getElementById('viaticoConfirmTexto');
    var viaticoConfirmSi = document.getElementById('viaticoConfirmSi');
    var viaticoEstado = { total: 0, cantidad: 0, viajes: [] };

    function fechaCorta(valor) {
      var partes = String(valor || '').split('-');
      if (partes.length === 3) {
        return partes[2] + '/' + partes[1] + '/' + partes[0];
      }
      return valor || '';
    }

    function listaViatico(viajes) {
      var filas = (viajes || []).map(function (item) {
        var detalle = [item.empresa, item.ruta]
          .filter(Boolean)
          .map(escapeHtml)
          .join(' · ');
        return '<li>' + detalle + ' — ' + escapeHtml(formatMoney(item.viatico)) + '</li>';
      }).join('');
      return filas ? '<ul class="mb-2 ps-3">' + filas + '</ul>' : '';
    }

    function detalleViatico(estado) {
      return 'Ya se registró <strong>' + escapeHtml(formatMoney(estado.total)) +
        '</strong> de viático para este chofer el <strong>' +
        escapeHtml(fechaCorta(fechaEl ? fechaEl.value : '')) + '</strong>:' +
        listaViatico(estado.viajes) +
        '<div class="small">El viático diario normal es $5. Si es un viaje adicional, no repitas los $5. ' +
        'Si es después de las 6 PM, puedes asignar $3 extra.</div>';
    }

    function mostrarAlertaViatico() {
      if (!viaticoAlerta) return;
      if (viaticoEstado.total > 0) {
        viaticoAlerta.innerHTML = detalleViatico(viaticoEstado);
        viaticoAlerta.classList.remove('d-none');
      } else {
        viaticoAlerta.innerHTML = '';
        viaticoAlerta.classList.add('d-none');
      }
    }

    function consultarViaticoDia() {
      var choferId = chofer ? chofer.value : '';
      var fecha = fechaEl ? fechaEl.value : '';
      if (!choferId || !fecha) {
        viaticoEstado = { total: 0, cantidad: 0, viajes: [] };
        mostrarAlertaViatico();
        return Promise.resolve(viaticoEstado);
      }

      var url = new URL(viaticoDiaUrl, window.location.origin);
      url.searchParams.set('chofer_id', choferId);
      url.searchParams.set('fecha', fecha);
      if (viajeId) url.searchParams.set('viaje_id', viajeId);

      return fetch(url.toString(), { headers: { 'Accept': 'application/json' } })
        .then(function (response) {
          return response.ok ? response.json() : { total: 0, cantidad: 0, viajes: [] };
        })
        .then(function (data) {
          viaticoEstado = {
            total: Number(data && data.total) || 0,
            cantidad: Number(data && data.cantidad) || 0,
            viajes: (data && data.viajes) || []
          };
          mostrarAlertaViatico();
          return viaticoEstado;
        })
        .catch(function () {
          viaticoEstado = { total: 0, cantidad: 0, viajes: [] };
          mostrarAlertaViatico();
          return viaticoEstado;
        });
    }

    function abrirViaticoModal(estado) {
      if (!viaticoModalEl || !(window.bootstrap && window.bootstrap.Modal)) {
        form.dataset.viaticoConfirmado = '1';
        form.submit();
        return;
      }
      if (viaticoConfirmTexto) viaticoConfirmTexto.innerHTML = detalleViatico(estado);
      window.bootstrap.Modal.getOrCreateInstance(viaticoModalEl).show();
    }

    var consultarViaticoDebounced = debounce(consultarViaticoDia, 300);
    if (chofer) chofer.addEventListener('change', consultarViaticoDebounced);
    if (fechaEl) fechaEl.addEventListener('change', consultarViaticoDebounced);

    form.addEventListener('submit', function (event) {
      if (form.dataset.viaticoConfirmado === '1') return;

      var choferId = chofer ? chofer.value : '';
      var fecha = fechaEl ? fechaEl.value : '';
      var montoViatico = viaticoEl ? parseNumber(viaticoEl.value) : 0;
      if (montoViatico <= 0 || !choferId || !fecha) return;

      event.preventDefault();
      if (form.dataset.viaticoConsultando === '1') return;
      form.dataset.viaticoConsultando = '1';

      consultarViaticoDia().then(function (estado) {
        form.dataset.viaticoConsultando = '0';
        if (estado && estado.total > 0) {
          abrirViaticoModal(estado);
        } else {
          form.dataset.viaticoConfirmado = '1';
          form.submit();
        }
      });
    });

    if (viaticoConfirmSi) {
      viaticoConfirmSi.addEventListener('click', function () {
        form.dataset.viaticoConfirmado = '1';
        var modal = window.bootstrap && window.bootstrap.Modal
          ? window.bootstrap.Modal.getInstance(viaticoModalEl)
          : null;
        if (modal) modal.hide();
        form.submit();
      });
    }

    consultarViaticoDia();

    aplicarPctPorDefecto(false);
    if (!editando) aplicarDescuentosPorDefecto();
    cargarCategorias(selectedCategoria);
    recalcular();
  }

  function escapeHtml(text) {
    var div = document.createElement('div');
    div.textContent = text === null || text === undefined ? '' : String(text);
    return div.innerHTML;
  }

  /* ---------------- Balances: campos según período ---------------- */
  function initPeriodoBalances() {
    var select = document.getElementById('periodo');
    if (!select) return;

    function apply() {
      var value = select.value;
      document.querySelectorAll('[data-periodo-field]').forEach(function (field) {
        var fields = field.dataset.periodoField.split(',');
        var visible = fields.indexOf(value) !== -1;
        field.classList.toggle('d-none', !visible);
      });
    }

    select.addEventListener('change', apply);
    apply();
  }
})();
