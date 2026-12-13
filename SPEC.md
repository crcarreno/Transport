# SPEC — Sistema Contable "Transporte" (Flask + MySQL)

Aplicación web para llevar la contabilidad gerencial de una empresa de transporte
(hoy 1 camión). Permite registrar viajes/servicios, gastos, cuentas por cobrar y por
pagar, pagos/abonos y ver balances por período (momento, semanal, quincenal, mensual).

## Stack y convenciones

- Python 3.10, Flask 3, Flask-SQLAlchemy 3, Flask-Login, Flask-Migrate, PyMySQL.
- BD MySQL `transporte` (config en `.env`, ya creada).
- Jinja2 + Bootstrap 5 (CDN) + Chart.js (CDN). UI **100% en español**.
- Dinero: `Numeric(12,2)` en BD, formato `$1.234,56` (coma decimal, punto de miles).
- Fechas: ISO en BD, se muestran `dd/mm/aaaa`.
- Nombres de archivos/código en inglés; textos de interfaz en español.

## Estructura de archivos

```
app/
  __init__.py          # create_app(): configura, inicializa extensiones, registra blueprints y CLI
  config.py            # YA EXISTE (no modificar)
  extensions.py        # YA EXISTE (db, login_manager, migrate) (no modificar)
  models.py            # modelos SQLAlchemy
  services.py          # lógica de negocio (tarifas, vencimientos, balances, documentos)
  cli.py               # comandos: seed-admin, seed-catalogos
  blueprints/
    auth.py dashboard.py catalogos.py viajes.py gastos.py cuentas.py balances.py reportes.py api.py
  templates/ ...       # (los crea el especialista frontend)
  static/ ...          # (los crea el especialista frontend)
migrations/            # generado por flask db init/migrate
run.py                 # YA EXISTE
scripts/import_html.py # importador de los HTML del Excel (otra fase)
```

`create_app()` debe: cargar `Config`, `db.init_app`, `login_manager.init_app`,
`migrate.init_app`, registrar todos los blueprints y `app.cli`.

Cargar usuario para Flask-Login con `@login_manager.user_loader`.

## Modelos (models.py)

Todos con `to_dict()` mínimo donde se indique. Usar `db.Model`.

**Usuario**: id, username (unique, 80), password_hash (255), nombre (120), activo (bool, True),
created_at. Métodos `set_password(pw)`, `check_password(pw)`. Implementa `UserMixin`.

**Empresa**: id, nombre (unique, 160), tipo Enum(`cliente`,`proveedor`,`ambos`) default `cliente`,
ruc (20), contacto (120), telefono (30), email (120), direccion (200), notas (Text),
retencion_pct Numeric(5,2) default 1.00, comision_pct Numeric(5,2) default 0,
ciclo_pago Enum(`por_viaje`,`semanal`,`quincenal`,`mensual`) default `mensual`,
dias_credito Integer default 0, dias_de_pago String(40) default "" (ej "15,30" o "viernes"),
dia_corte Integer nullable (1-31), activo bool default True. Relaciones: tarifas, viajes.

**Chofer**: id, nombre (120), cedula (20, unique nullable), licencia (40), telefono (30),
email (120), pct_conductor Numeric(5,2) default 21.00, activo bool True, notas Text.

**Camion**: id, placa (unique, 20), marca (60), modelo (80), anio Integer nullable,
capacidad (60), cuota_mensual Numeric(12,2) default 0, rendimiento_km_gal Numeric(6,2) default 10,
activo bool True, notas Text.

**Categoria**: id, empresa_id FK (obligatorio), codigo (20), descripcion (120), activo bool True.
UniqueConstraint(empresa_id, codigo). Cada empresa tiene sus propias categorías.

**Ruta**: id, empresa_id FK (obligatorio), nombre (120), codigo (20), uen (40),
tipo_ruta Enum(`Interna`,`Externa`), descripcion (Text), activo bool True.
UniqueConstraint(empresa_id, nombre). Cada empresa tiene sus propias rutas.

**Tarifa**: id, empresa_id FK, ruta_id FK, categoria_id FK, valor Numeric(12,2) default 0.
UniqueConstraint(empresa_id, ruta_id, categoria_id). Relaciones a empresa/ruta/categoria.

**Viaje**: id, fecha Date (not null),
empresa_id FK, chofer_id FK nullable, camion_id FK nullable, ruta_id FK nullable, categoria_id FK nullable,
num_guia (40), base_origen (120), destino_texto (120),
tarifa, peaje, viatico, combustible, otros_gastos, estiva_chofer, estiba_ayudante Numeric(12,2) default 0,
pct_chofer Numeric(5,2) nullable, pct_cia Numeric(5,2) default 0,
valor_chofer Numeric(12,2) default 0,
estado_cobro Enum(`pendiente`,`parcial`,`cobrado`) default `pendiente`,
fecha_vencimiento Date nullable, fecha_cobro Date nullable, notas Text, created_at DateTime.
Propiedades: `estiva_total` = estiva_chofer + estiba_ayudante; `total_costos` y `utilidad`
NO incluyen la estiva (es recuperable). `utilidad` = tarifa - (peaje+viatico+combustible+otros_gastos+valor_chofer).
Nota: `combustible` del viaje es legado y NO se usa para reportes; la utilidad por viaje usa el
combustible estimado por reparto (ver Regla 7). El gasto real vive en `Gasto` tipo combustible.
La estiva se suma al monto del `Documento` de cobro del viaje (tarifa + estiva).

**Gasto**: id, fecha Date, tipo Enum(`combustible`,`mantenimiento`,`peaje`,`viatico`,`sueldo`,`comida`,`otros`),
vehiculo_id FK (Camion) nullable, proveedor_id FK (Empresa) nullable, descripcion (200), comprobante (60),
galones Numeric(10,2) nullable, odometro Numeric(12,2) nullable,
rendimiento_km_gal Numeric(6,2) nullable (autonomia de la carga de combustible),
monto Numeric(12,2) default 0,
viaje_id FK (Viaje) nullable (usado por el gasto automatico de viatico),
estado_pago Enum(`pendiente`,`pagado`) default `pendiente`,
fecha_vencimiento Date nullable, fecha_pago Date nullable, notas Text, created_at.

**Documento** (cuenta por cobrar si tipo=`cobro`, por pagar si `pago`):
id, tipo Enum(`cobro`,`pago`), empresa_id FK nullable, acreedor_nombre (160) (para deudas a personas),
concepto (200), monto_total Numeric(12,2), fecha_emision Date, fecha_vencimiento Date nullable,
estado Enum(`pendiente`,`parcial`,`pagado`) default `pendiente`,
viaje_id FK nullable, gasto_id FK nullable, notas Text, created_at,
anulado bool False, anulado_at DateTime, anulado_motivo Text.
Propiedades: `monto_pagado` (suma de abonos NO anulados), `saldo` (monto_total - monto_pagado).

**Abono**: id, documento_id FK, fecha Date, monto Numeric(12,2),
metodo Enum(`efectivo`,`transferencia`,`cheque`,`otro`) default `efectivo`,
referencia (80), notas Text, created_at, anulado bool False, anulado_at DateTime,
anulado_motivo Text.

**CostoFijo**: id, concepto (160), empresa_id FK nullable, acreedor_nombre (160),
monto Numeric(12,2), periodicidad Enum(`semanal`,`quincenal`,`mensual`) default `mensual`,
dia_vencimiento Integer nullable, activo bool True, notas Text.

**Parametro**: id, clave (unique, 60), valor (120), descripcion (200).

**PeriodoCierre**: id, nombre (120), tipo Enum(`semanal`,`quincenal`,`mensual`,`personalizado`),
fecha_inicio Date, fecha_fin Date, total_ingresos, total_gastos, utilidad, total_cxc, total_cxp,
saldo_caja Numeric(12,2) default 0, created_at, notas Text.

## Reglas de negocio (services.py)

1. **Búsqueda de tarifa**: `tarifa_para(empresa_id, ruta_id, categoria_id)` devuelve el valor o None.
2. **Vencimiento de viaje** `calcular_vencimiento(fecha, empresa)`:
   - `por_viaje`: fecha + dias_credito.
   - `semanal`: fin de la semana de `fecha` (domingo) + dias_credito.
   - `quincenal`: si día <= 15 → día 15 del mismo mes; si no → último día del mes; + dias_credito.
   - `mensual`: último día del mes de `fecha` + dias_credito.
   - Si `empresa.dias_de_pago` contiene días (ej "15,30"), usar el próximo día de pago >= fecha y sumar dias_credito.
3. **Al crear un Viaje** con empresa y tarifa > 0: crear `Documento(tipo='cobro', monto_total=tarifa,
   fecha_emision=fecha, fecha_vencimiento=calcular_vencimiento(...), viaje_id=viaje.id)`.
   Al editar tarifa/fecha/empresa, actualizar el documento asociado. Al eliminar viaje, eliminar su documento.
4. **Al registrar un Gasto** con `estado_pago='pendiente'`: crear `Documento(tipo='pago', monto_total=monto,
   fecha_emision=fecha, fecha_vencimiento=gasto.fecha_vencimiento, gasto_id=gasto.id)`.
5. **Abonar** a un documento: sumar abonos, recalcular estado (`pagado` si saldo<=0, `parcial` si >0);
   si es cobro y tiene viaje → actualizar `viaje.estado_cobro` y `fecha_cobro`.
6. **Balances** `resumen_periodo(desde, hasta)`:
   - ingresos = sum(viaje.tarifa) con fecha en rango.
   - gastos = sum(gasto.monto) con fecha en rango, desglosado por tipo.
   - utilidad = ingresos - gastos.
   - cxc = sum(documento.saldo) tipo cobro con fecha_emision <= hasta.
   - cxp = sum(documento.saldo) tipo pago con fecha_emision <= hasta.
   - saldo_caja = ingresos cobrados (abonos tipo cobro) - pagos (abonos tipo pago) en rango.
   - vencido_cxc / vencido_cxp = saldo de documentos con fecha_vencimiento < hoy y estado != pagado.
   - por_empresa: facturado, cobrado, pendiente por empresa.
7. **Combustible estimado y rendimiento**:
   - El gasto real es `Gasto` tipo `combustible` (fecha, galones, monto, odometro, vehiculo).
   - Rendimiento real por carga (tanque a tanque): `km = odometro_actual - odometro_anterior`
     del mismo camión; `rendimiento = km / galones_de_la_carga`. El odómetro debe ser creciente.
   - `estimacion_combustible_mes(anio, mes)` reparte las compras reales del mes entre los viajes
     del mes por peso = `tarifa_viaje / suma(tarifas del mes)` (si la suma es 0, reparto igual),
     calculando `galones_est`, `costo_est = costo_mes * peso` y `km_est = km_mes * peso`
     (km real por odómetro; si no hay, `galones * rendimiento de referencia`).
   - La suma de `costo_est` de los viajes del mes equivale a las compras reales (no altera el gasto).
   - `resumen_combustible(desde, hasta)` agrega por ruta/mes, incluye cargas con km/rendimiento,
     rendimiento del periodo y alertas (compras sin viajes, viajes sin compras, sin odómetro).
   - Parámetros de respaldo: `precio_diesel` y `rendimiento_km_gal`.
   - En Gastos de combustible, al ingresar el monto se calculan los galones (`monto / precio_diesel`);
     si faltan en el POST, el servidor los calcula. `rendimiento_km_gal` del gasto se precarga del
     camión o parámetro y es editable. `GET /gastos/<id>` muestra el detalle:
     precio por galón, galones, autonomía, km estimados (`galones * autonomia`), odómetro,
     km reales y rendimiento real.
8. **Viáticos como gasto**: al guardar/editar un viaje se crea/actualiza un `Gasto` tipo `viatico`
   ligado (`viaje_id`), con monto = `viaje.viatico`, estado `pagado` y fecha = fecha del viaje.
   Si el viático es 0 se elimina. Al eliminar el viaje se elimina su gasto de viático. El gasto
   suma a los gastos globales del período; la utilidad por viaje también lo descuenta.
9. **Saldar deuda**: `POST /documentos/<id>/saldar` registra un abono por el saldo restante
   (fecha hoy, efectivo) y deja la cuenta pagada; requiere confirmación en la UI.
   La CxC de un viaje se crea automáticamente (tarifa + estiva) y se presenta como "cuenta".
10. **Anulaciones (soft delete)**: abonos y cuentas no se borran; se marcan `anulado=True`
    con `anulado_at` y `anulado_motivo` obligatorio. Los anulados se excluyen de saldos,
    CxC/CxP, dashboard y vencimientos. Rutas: `GET/POST /abonos/<id>/anular`,
    `GET/POST /documentos/<id>/anular` y listado `GET /anulaciones`. Las cuentas por cobrar
    y por pagar se ordenan por `fecha_emision` descendente. Una cuenta solo se puede eliminar
    si no tiene abonos vigentes (los anulados no bloquean).
11. **Cuenta por cobrar del viaje (vigente)**: `cuenta_cobro_vigente(viaje_id)` = documento tipo
    `cobro`, vinculado y no anulado (máx. una por viaje). Un viaje nuevo la genera automáticamente;
    un viaje editado solo actualiza la vigente y, si no tiene (anulada/eliminada), NO se recrea sola.
    `POST /viajes/<id>/generar-cuenta` y la opción de viaje en `GET/POST /documentos/nuevo`
    permiten crearla explícitamente. En `Nueva cuenta` con viaje, el monto es fijo = tarifa + estiva.
    El listado y el formulario de viajes muestran el estado: Vigente / Anulada / Sin CxC, con botón
    para generar cuando no hay vigente.

## Persistencia de filtros (`return_to`)
- Los listados con filtros propagan `return_to` (query string actual) a Nuevo/Editar/Eliminar.
- Formularios incluyen `return_to` como campo oculto; al guardar/eliminar redirigen a esa URL
  validada (solo rutas locales con `safe_return`). El botón **Limpiar** apunta al listado sin query.
- No se usa sesión: si el usuario sale del módulo, los filtros se pierden (por diseño).

## Rutas HTTP y templates

### Auth
- `GET/POST /login` → `auth/login.html` (blueprint `auth`, endpoint `login`)
- `GET /logout` → endpoint `logout` (POST también aceptado)

### Dashboard
- `GET /` → `dashboard.html` (blueprint `dashboard`, endpoint `index`).
  Contexto: KPIs mes actual (ingresos, gastos, utilidad, cxc, cxp), próximos vencimientos (7 y 30 días),
  últimos 6 meses para gráfico, top empresas por cobrar.

### Catálogos (blueprint `catalogos`)
Cada entidad tiene: lista `GET /<entidad>` (template `catalogos/<entidad>_index.html`),
`GET/POST /<entidad>/nuevo` y `GET/POST /<entidad>/<int:id>/editar` (`catalogos/<entidad>_form.html`),
`POST /<entidad>/<int:id>/eliminar`.
Entidades y prefijos: `empresas`, `choferes`, `camiones`, `rutas`, `categorias`, `tarifas`,
`parametros`, `costos-fijos` (snake: costos_fijos).
Endpoint names: `catalogos.empresas`, `catalogos.empresa_nuevo`, `catalogos.empresa_editar`,
`catalogos.empresa_eliminar`, etc. (singular para acciones).
Tarifas: lista con filtro `?empresa_id=`, formulario con selects empresa/ruta/categoría y valor.

### Viajes (blueprint `viajes`)
- `GET /viajes` → `viajes/index.html` (filtros: empresa, desde, hasta, estado_cobro)
- `GET/POST /viajes/nuevo` → `viajes/form.html`
- `GET/POST /viajes/<int:id>/editar` → `viajes/form.html`
- `POST /viajes/<int:id>/eliminar`
Campos del form: fecha, empresa (select), chofer, camion, ruta (autocompletar), categoria,
num_guia, base_origen, tarifa, peaje, viatico, combustible, otros_gastos, estiva_chofer,
estiba_ayudante, pct_chofer, pct_cia, notas.
Al guardar: calcular `valor_chofer = tarifa * pct_chofer/100` (pct_chofer o chofer.pct_conductor),
crear/actualizar documento de cobro.

### Gastos (blueprint `gastos`)
- `GET /gastos` → `gastos/index.html` (filtros tipo, desde, hasta)
- `GET/POST /gastos/nuevo`, `GET/POST /gastos/<id>/editar`, `POST /gastos/<id>/eliminar`
Templates `gastos/index.html`, `gastos/form.html`.

### Cuentas / Cobros / Pagos (blueprint `cuentas`)
- `GET /por-cobrar` → `cuentas/por_cobrar.html` (documentos tipo cobro; filtros empresa/estado; agrupado con saldo;
  ordenado por `fecha_emision` desc). El concepto incluye la ruta y un botón de info abre un modal con el detalle del viaje.
- `GET /por-pagar` → `cuentas/por_pagar.html` (documentos tipo pago)
- `GET /documentos/<int:id>` → `cuentas/detalle.html` (documento + abonos + formulario abono)
- `POST /documentos/<int:id>/abonar` (crea Abono y recalcula estado)
- `GET /pagos` → `cuentas/pagos.html` (listado de abonos con filtros fecha/tipo)
- `GET/POST /documentos/nuevo` → `cuentas/form.html` (documento manual: cobro/pago, empresa o acreedor, concepto, monto, fechas)
- `POST /documentos/<int:id>/eliminar`

### Balances (blueprint `balances`)
- `GET /balances` → `balances/index.html`. Query params: `periodo` (`momento`,`semanal`,`quincenal`,`mensual`,`personalizado`),
  `fecha` (para momento), `desde`, `hasta`. Si no vienen, usar mes actual. Contexto de `resumen_periodo`
  + desglose por tipo de gasto, por empresa, por ruta, y lista de vencimientos.
- `POST /balances/cerrar` guarda un `PeriodoCierre`.

### Reportes (blueprint `reportes`)
- `GET /reportes` → `reportes/index.html` con resumen por empresa y por ruta y por mes (query params desde/hasta).

### API JSON (blueprint `api`, url_prefix `/api`)
- `GET /api/rutas?empresa_id=<id>&q=<texto>&categoria_id=<id>` → `[{"id","nombre","codigo","tipo_ruta","descripcion","valor"}]`.
  Devuelve TODAS las rutas de esa empresa (aunque no tengan tarifa); `valor` = tarifa para
  `categoria_id` si se pasa, si no la primera tarifa encontrada, o `null` si no hay tarifa.
  Filtra por `q` en nombre/codigo/descripcion (LIKE).
- `GET /api/tarifa?empresa_id=&ruta_id=&categoria_id=` → `{"valor": 123.45}` o `{"valor": null}`.
  Valida que ruta y categoría pertenezcan a la empresa.
- `GET /api/empresas?q=` → `[{"id","nombre"}]` (clientes activos).
- `GET /api/categorias?empresa_id=&ruta_id=` → categorías de esa empresa; si hay `ruta_id`, incluye `valor`.

## CLI (cli.py)
- `flask seed-admin`: crea/actualiza usuario admin desde `.env` (ADMIN_USERNAME/ADMIN_PASSWORD).
- `flask seed-catalogos`: crea categorías B9..P60, una empresa "Unitransport" y "LaarCourier",
  un camión y un chofer de ejemplo (idempotente).

## Criterios de aceptación (backend)
- `flask db init` (una vez), `flask db migrate -m "init"`, `flask db upgrade` funcionan sin error.
- `flask seed-admin` crea admin; login funciona.
- Crear empresa+ruta+categoría+tarifa y luego `/api/tarifa` devuelve el valor.
- Crear viaje genera documento de cobro con vencimiento según ciclo de pago.
- Abonar documento actualiza saldo/estado y viaje.estado_cobro.
- `/balances` calcula totales sin error.
- Todas las rutas listadas existen y responden (200 autenticado, 302 a login si no).
