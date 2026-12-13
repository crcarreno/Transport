# Transporte — Sistema de gestión y contabilidad

Aplicación web para administrar la operación y la contabilidad de una empresa de transporte.
Permite registrar viajes, gastos, costos fijos, cuentas por cobrar/pagar, pagos, sueldos de
choferes y generar balances y reportes gerenciales por período.

Está pensada para una operación con uno o varios camiones, rutas y empresas clientes, con
tarifarios propios por empresa y control de cobros/pagos con vencimientos.

---

## Características principales

### Dashboard
- Ingresos, gastos y utilidad del mes.
- Total por cobrar y por pagar.
- Vencimientos próximos (7 y 30 días) y vencidos.
- Gráfico de los últimos meses y principales deudores.

### Catálogos (mantenimiento)
- **Empresas**: clientes/proveedores, RUC, contacto, retención, comisión y condiciones de pago
  (por viaje, semanal, quincenal o mensual; días de crédito y días de pago).
- **Choferes**: cédula, licencia, porcentaje de conductor y estado.
- **Camiones**: placa, marca, modelo, año, capacidad, cuota mensual y rendimiento km/galón.
- **Rutas**: por empresa, con código, UEN, tipo (interna/externa) y descripción.
- **Categorías**: por empresa (B9, B18, B27, etc.).
- **Tarifas**: por empresa + ruta + categoría.
- **Parámetros**: precio del diésel, rendimiento por defecto y otros valores de cálculo.
- **Costos fijos**: gastos recurrentes con periodicidad mensual, quincenal o semanal.

### Viajes
- Registro de servicios por empresa, ruta, categoría, chofer, camión y fecha.
- **Autocompletado de rutas** filtrado por empresa y **tarifa automática** según ruta y categoría.
- Cálculo de conductor, peajes, viáticos, combustible estimado y utilidad.
- Generación automática de la **cuenta por cobrar** del viaje (`tarifa + estiva`).
- Una sola CxC **vigente** por viaje; se puede generar explícitamente si fue anulada/eliminada.
- Estiva del chofer tratada como **recuperable** (no reduce la utilidad).
- **Aviso de viático duplicado**: si el chofer ya tiene viático el mismo día, se muestra el detalle y se pide confirmación antes de guardar.
- **Retención y comisión por empresa**: porcentajes sobre la tarifa, CxC neta, override por viaje y retención recuperada manual. Ambas reducen la utilidad; la comisión se incluye en gastos y la retención se muestra como recuperable.
- **Imágenes de guía**: varias por viaje (JPG/JPEG/PNG/WEBP), objetivo 1 MB, compresión automática y modal en la lista.
- **Sidebar ocultable** en escritorio con botón flotante y estado persistido en el navegador.
- Estado de cobro, vencimiento y filtros por empresa, fecha y estado.

### Gastos
- Tipos: combustible, mantenimiento, peaje, viático, sueldo, comida y otros.
- **Combustible**:
  - Cálculo automático de galones desde el monto y el precio del diésel.
  - Autonomía km/galón por carga y km estimados.
  - Detalle con precio por galón, galones, autonomía, km estimados, odómetro y rendimiento real.
- Vínculo opcional del gasto con un **viaje**.
- Los **viáticos** de cada viaje se generan automáticamente como gasto pagado ligado al viaje.
- Estado de pago y generación de cuenta por pagar cuando queda pendiente.

### Cuentas por cobrar y por pagar
- Listados agrupados por empresa/acreedor y ordenados por fecha de emisión.
- Registro de **abonos** parciales o totales.
- Botón **“Saldar deuda”** para cobrar/pagar el saldo restante con confirmación.
- **Fecha de vencimiento editable** manualmente; se conserva frente a ediciones del viaje/gasto.
- **Anulaciones** con motivo obligatorio (documentos y abonos); los anulados no afectan saldos.
- Detalle de la cuenta con historial de abonos.

### Costos fijos
- Generación **manual por mes** desde el catálogo.
- Reglas de fechas:
  - mensual: día de vencimiento o último día;
  - quincenal: día 15 y último día;
  - semanal: días 1, 8, 15, 22 y 29.
- Genera gastos tipo `costo_fijo` pendientes y sus cuentas por pagar.
- Idempotente: no duplica un costo fijo para la misma fecha.

### Sueldos
- Liquidaciones **quincenales** por chofer (Q1: 1-15, Q2: 16-fin).
- Base calculada como porcentaje de los viajes (`valor_chofer`).
- Incluye viáticos del período (ya pagados, se descuentan), estiva del chofer y otros rubros.
- **Préstamos** con cuotas (ej. celular a 12 meses) y **adelantos** puntuales.
- Deducciones se difieren si el devengado no alcanza (no genera neto negativo).
- **Vista previa automática** antes de generar: rubros y detalle de viajes.
- Genera gasto tipo `sueldo` y dos cuentas por pagar:
  - **CxP sueldo** (gasto real);
  - **CxP estiva** (recuperable, pass-through).
- **Reporte PDF** formal con cálculo, viajes, deducciones, totales y firmas.
- **Anulación** con motivo: quita las CxP, elimina el gasto, revierte cuotas/adelantos y permite
  regenerar la liquidación.

### Balances y reportes
- Balances gerenciales por **momento, semana, quincena, mes o rango personalizado**.
- Ingresos, gastos, utilidad, CxC, CxP, flujo de caja y vencimientos.
- Reportes por empresa, ruta, mes y **combustible estimado por ruta**.
- Conciliación de combustible comprado vs. estimado.
- **Proyección de caja del mes** en el dashboard (cobros/pagos reales y proyectados).
- Navegación **Anterior/Siguiente** en viajes, gastos, CxC/CxP y sueldos.

### API interna
- Autocompletado de rutas, categorías y tarifas para el formulario de viajes.

### Importador de datos
- `scripts/import_html.py` importa datos desde los HTML exportados de Google Sheets.
- Soporta `--dry-run` (no escribe) y `--reset` (solo datos marcados como importados).

### Configuración
- Menú desplegable **Configuración** (solo administradores):
  - **Logs**: errores, inicios de sesión y acciones de usuarios, con filtros, paginación,
    detalle de traceback y limpieza por antigüedad.
  - **Usuarios**: crear, editar, activar/desactivar, resetear contraseña y eliminar.
  - **Permisos**: roles básicos `admin` / `operador`.
  - **Respaldos**: crear respaldo de la base, descargarlo, restaurar desde la lista o subir un `.sql/.sql.gz`. La restauración crea un respaldo de seguridad antes de reemplazar la base. Requiere `mysqldump` y `mysql` en el servidor (configurables con `MYSQLDUMP_BIN` y `MYSQL_BIN`).
- `admin` accede a todo; `operador` a los módulos operativos (Configuración queda restringida).

### Versionamiento y builds
- La versión y el build viven en `version.json` y se muestran en el **dashboard**.
- Endpoint público `GET /version` para comparar local vs. producción.
- Antes de subir cambios:

```bash
python scripts/bump_version.py              # incrementa build
python scripts/bump_version.py --part patch # 1.1.0 -> 1.1.1
python scripts/bump_version.py --part minor # 1.1.0 -> 1.2.0
```

- GitHub Actions (`.github/workflows/build.yml`) valida y publica un artifact
  `transporte-v<version>-build<build>.zip` en cada push a `main`/`master`.
- Se puede sobrescribir la versión mostrada con las variables `APP_VERSION` y `APP_BUILD`.

---

## Tecnologías

- **Python 3.10**
- **Flask 3**
- **Flask-SQLAlchemy** + **MySQL 8** (PyMySQL)
- **Flask-Login** (autenticación)
- **Flask-Migrate** (Alembic)
- **Jinja2 + Bootstrap 5** (interfaz)
- **ReportLab** (PDF de sueldos)
- **unittest** (pruebas)

---

## Requisitos

- Python 3.10 o superior
- MySQL 8 (o MariaDB compatible)
- Git
- Windows, Linux o macOS

---

## Instalación

### 1. Clonar el repositorio

```bash
git clone <URL_DEL_REPOSITORIO>
cd Transport
```

### 2. Crear y activar el entorno virtual

**Windows (PowerShell):**
```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**Linux / macOS:**
```bash
python3 -m venv .venv
source .venv/bin/activate
```

### 3. Instalar dependencias

```bash
pip install -r requirements.txt
```

### 4. Configurar variables de entorno

Copia el archivo de ejemplo y edítalo:

```bash
cp .env.example .env
```

En Windows:
```powershell
Copy-Item .env.example .env
```

Edita `.env` con tus datos reales:

```env
SECRET_KEY=una_clave_larga_y_segura
FLASK_APP=run.py
FLASK_DEBUG=1
APP_HOST=127.0.0.1
APP_PORT=5000

MYSQL_HOST=127.0.0.1
MYSQL_PORT=3306
MYSQL_DATABASE=transporte
MYSQL_USER=appuser
MYSQL_PASSWORD=tu_clave_mysql

ADMIN_USERNAME=admin
ADMIN_PASSWORD=tu_clave_admin
```

> `.env` está en `.gitignore`. **No subas credenciales reales al repositorio.**

### 5. Crear la base de datos MySQL

Con un usuario administrador de MySQL:

```sql
CREATE DATABASE transporte CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'appuser'@'%' IDENTIFIED BY 'tu_clave_mysql';
GRANT ALL PRIVILEGES ON transporte.* TO 'appuser'@'%';
FLUSH PRIVILEGES;
```

> Ajusta usuario, contraseña y host según tu entorno. Deben coincidir con `.env`.

### 6. Aplicar migraciones

```bash
flask db upgrade
```

Verificar estado:

```bash
flask db check
```

### 7. Crear el usuario administrador y catálogos iniciales

```bash
flask seed-admin
flask seed-catalogos
```

`seed-admin` usa `ADMIN_USERNAME` y `ADMIN_PASSWORD` del `.env`.
`seed-catalogos` crea categorías y empresas de ejemplo si no existen.

### 8. Ejecutar la aplicación

```bash
python run.py
```

Abre en el navegador:

```
http://127.0.0.1:5000
```

> El puerto se toma de `APP_PORT` en `.env`.

### 9. (Opcional) Importar datos desde los HTML de Excel

```powershell
.\.venv\Scripts\python.exe scripts\import_html.py --dry-run
.\.venv\Scripts\python.exe scripts\import_html.py
```

- `--dry-run`: procesa y reporta sin escribir.
- `--reset`: borra únicamente lo marcado como importado.

---

## Uso rápido

1. Configura **empresas, rutas, categorías y tarifas** por empresa.
2. Registra **choferes y camiones**.
3. Registra los **viajes**: la ruta se autocompleta y la tarifa se calcula.
4. Registra **gastos** de combustible, mantenimiento, peajes, etc.
5. Genera **costos fijos** del mes desde su catálogo.
6. Genera **sueldos** por quincena (con vista previa), revisa el PDF y paga.
7. Consulta **balances, reportes y vencimientos**.

---

## Estructura del proyecto

```
app/
  __init__.py        fábrica de la aplicación y registro de blueprints
  config.py          configuración (lee .env)
  extensions.py      SQLAlchemy, Login, Migrate
  models.py          modelos de datos
  services.py        reglas de negocio y cálculos
  urls.py            utilidades de filtros/return_to
  logging_db.py      registro de logs en MySQL
  security.py        decorador admin_required
  version.py         lectura de versión/build
  cli.py             comandos seed-admin y seed-catalogos
  pdf_sueldos.py     generación de PDF con ReportLab
  blueprints/        auth, dashboard, catalogos, configuracion, viajes,
                     gastos, cuentas, balances, reportes, api, sueldos
  templates/         vistas Jinja2 por módulo
  static/            CSS/JS
migrations/          migraciones Alembic
scripts/             importador de HTML y bump_version.py
tests/               pruebas unittest
.ai/                 protocolo y memoria del proyecto
.github/workflows/   build y artifact de GitHub
version.json         versión y número de build
.env.example         variables de entorno de ejemplo
run.py               punto de entrada
requirements.txt     dependencias
```

---

## Reglas de negocio clave

- **Rutas y categorías por empresa**: cada empresa tiene su propio catálogo y tarifario.
- **Tarifa automática** por empresa + ruta + categoría.
- **CxC del viaje**: se genera automáticamente por `tarifa + estiva`; una sola vigente por viaje.
- **Estiva recuperable**: no reduce la utilidad; se cobra a la empresa y se paga al chofer con el sueldo.
- **Viáticos**: se registran automáticamente como gasto pagado y se descuentan en la liquidación.
- **Combustible real** en Gastos; el estimado se calcula por mes y ruta para análisis.
- **Costos fijos**: generación manual por mes; crean gasto pendiente y CxP.
- **Sueldos**:
  - dos quincenas por mes;
  - base desde `valor_chofer`;
  - viáticos ya pagados se descuentan;
  - estiva neutral (CxP sueldo + CxP estiva);
  - préstamos por cuotas y adelantos;
  - deducciones se difieren si no alcanza el devengado;
  - anulación con reversión y regeneración.
- **Anulaciones**: baja lógica con motivo; no afectan saldos ni reportes.
- **Vencimiento manual**: se conserva aunque se edite el viaje/gasto.
- **Filtros**: se mantienen al editar/volver mediante `return_to`.
- **Usuarios y roles**: `admin` (todo) y `operador` (módulos operativos). Configuración es solo admin.
- **Logs**: errores, login y acciones de usuarios se guardan en MySQL y se consultan desde Configuración.
- **Versión/build**: visible en dashboard y en `GET /version`; se incrementa antes de subir a GitHub.

---

## Comandos útiles

```bash
# Base de datos
flask db upgrade
flask db check

# Usuarios / catálogos iniciales
flask seed-admin
flask seed-catalogos

# Versión / build antes de subir a GitHub
python scripts/bump_version.py

# Importación
python scripts/import_html.py --dry-run
python scripts/import_html.py --reset

# Reajuste histórico de retenciones/comisiones
python scripts/reajustar_retenciones.py --dry-run
python scripts/reajustar_retenciones.py --apply --lote RET-2026-01
python scripts/reajustar_retenciones.py --rollback-lote RET-2026-01

# Pruebas
python -m unittest discover -s tests -v
```

---

## Pruebas

La suite usa `unittest`:

```bash
python -m unittest discover -s tests -v
```

Algunas pruebas de solo lectura verifican datos reales; las pruebas de escritura usan una base
de pruebas (`transporte_test`).

---

## Seguridad

- Nunca subas `.env` ni credenciales reales a Git.
- Cambia `SECRET_KEY`, la contraseña de MySQL y la del administrador.
- Usa `FLASK_DEBUG=0` en producción.
- Para producción, sirve la app con un servidor WSGI (Waitress, Gunicorn, etc.) detrás de HTTPS.
- Otorga a MySQL solo los permisos necesarios sobre la base `transporte`.

---

## Documentación interna y mantenimiento

- `.ai/docs/` contiene arquitectura, reglas de negocio, modelo de datos, decisiones, pendientes
  y changelog.
- `.ai/protocols.json` define las reglas de trabajo del proyecto.
- Grafo de conocimiento (Graphify):

```bash
graphify update .
```

- Reporte generado en `graphify-out/GRAPH_REPORT.md`.
- `SPEC.md` contiene la especificación técnica detallada.

---

## Estado y pendientes

- Préstamos/adelantos que exceden el devengado se difieren automáticamente.
- Los viajes nuevos pueden quedar sin chofer; se recomienda asignarlo antes de liquidar.
- No hay bloqueo de períodos cerrados ni auditoría de usuario en anulaciones.
- El PDF usa fuentes estándar; se puede personalizar con logo/plantilla corporativa.
