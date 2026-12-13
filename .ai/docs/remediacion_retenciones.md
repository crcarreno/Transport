# Plan de remediación — reajuste de retenciones y comisiones

## Estado actual
- UI, migración y scripts implementados.
- Respaldo local verificado y lote `RET-LOCAL-20261213` aplicado.
- Suite MySQL: 86 tests OK.
- Pendiente: replicar el procedimiento en el VPS con su propio respaldo.

## Alcance
- Reajuste masivo de viajes, CxC y abonos históricos para aplicar retención y comisión por empresa.
- La **UI de Empresa ya existe** y ya tiene `retencion_pct` y `comision_pct`; no se debe reimplementar.
- La UI de **Viaje/CxC** ya incluye override por viaje, cálculo de montos, neto a cobrar y retención recuperada.
- La UI de **Configuración > Respaldos** ya permite crear, descargar y restaurar respaldos.
- Este documento define qué hacer si falla la migración, el dry-run, la aplicación del ajuste o la validación posterior.

## Principios de seguridad
1. No tocar datos sin un respaldo verificado.
2. Ejecutar siempre un dry-run antes de aplicar.
3. Aplicar por lotes/empresa, en transacciones, con auditoría de valores anteriores y nuevos.
4. No borrar abonos históricos: la diferencia se registra con `AjusteCobro` negativo.
5. No tocar CxC anuladas.
6. La restauración del respaldo es la remediación maestra; el rollback por auditoría es solo para fallos acotados.
7. Mantener la aplicación detenida durante la ventana de ajuste.

## Respaldos obligatorios
Antes de cualquier cambio deben existir dos respaldos:

| Respaldo | Momento | Uso |
|---|---|---|
| **B0** | Antes de la migración de esquema | Restaurar la app y la BD al estado anterior completo. |
| **B1** | Después de la migración de esquema y antes de aplicar el ajuste de datos | Reintentar el script de datos sin volver a migrar. |

Cada respaldo debe:
- estar comprimido (`.sql.gz`);
- tener checksum SHA256;
- haberse restaurado en una base temporal y validado con conteos;
- conservarse fuera del servidor de producción;
- incluir respaldo de `instance/uploads` si se modificó el despliegue.

## Puntos de fallo y respuesta

| Fase | Falla | Acción |
|---|---|---|
| Preflight | No hay conexión, respaldo falla o no restaura | Abortar. No continuar. Corregir backup/conexión. |
| Migración | Error de Alembic o DDL | `flask db downgrade` a la revisión anterior; si falla, restaurar **B0**. |
| Dry-run | Totales no cuadran, excepciones no explicadas | Abortar. Corregir script. No aplicar. |
| Aplicación | Error en un lote | Rollback de la transacción de ese lote. Revisar causa y reintentar desde B1. |
| Aplicación | Lote confirmado con datos incorrectos | Rollback por auditoría si no hubo cambios posteriores; si no, restaurar **B1** y reintentar. |
| Validación | Saldos negativos, CxC mal cerradas, totales distintos | Congelar app. Evaluar corrección puntual o restaurar **B1**. |
| Post-deploy | Error 500, páginas rotas, cálculos inconsistentes | Rollback de código y/o restaurar **B0/B1** según corresponda. |

## Criterios de aborto
Detener el proceso si ocurre cualquiera de estos casos:
- El respaldo no se puede restaurar en una base temporal.
- El dry-run reporta diferencias de totales mayores a `0.01`.
- Hay CxC con saldo negativo no incluidas en la lista de excepciones.
- Hay sobrepagos o CxC parciales sin regla definida.
- El número de filas afectadas no coincide con el dry-run.
- Una CxC anulada fue modificada.
- La aplicación queda con errores 500 o los reportes no cuadran.
- Se detectan escrituras de usuarios durante la ventana.

## Procedimiento general de remediación

### 1. Declarar incidente y congelar
- Detener Gunicorn/servicio de la app.
- Bloquear el acceso de usuarios.
- Anotar hora, lote, empresa y fase donde falló.
- No reintentar a ciegas.

### 2. Preservar evidencia
- Copiar logs de la app y de MySQL.
- Guardar el CSV del dry-run y el resumen del lote.
- Guardar el `lote_id` y los `reajuste_detalles`.
- Si hubo cambios parciales, tomar un respaldo del estado fallido (**B2**) antes de restaurar, solo para análisis.

### 3. Elegir la remediación
Orden de preferencia:
1. **Rollback de transacción** si el error ocurrió antes del commit.
2. **Rollback por auditoría** si el lote quedó confirmado y no hubo cambios posteriores.
3. **Restaurar B1** si el esquema es el nuevo pero los datos quedaron mal.
4. **Restaurar B0** si hay que volver también al esquema y código anterior.

## Rollback por auditoría
Aplica solo si:
- el lote está identificado (`reajuste_lote_id`);
- no hubo ediciones posteriores en los viajes/CxC afectados;
- el estado fallido está respaldado.

Acciones:
1. Eliminar los `AjusteCobro` creados por el lote.
2. Restaurar en `Documento` los valores anteriores de `monto_bruto`, `monto_total` y estado.
3. Restaurar en `Viaje` los valores anteriores de retención, comisión, neto y campos de reajuste.
4. Recalcular `Documento.monto_pagado`, `saldo` y estado.
5. Recalcular `Viaje.estado_cobro`.
6. Restaurar marcas de retención recuperada solo si el lote las hubiera tocado; el reajuste histórico no las toca.
7. Verificar contra `reajuste_detalles`.
8. Registrar el rollback en la auditoría.

Si cualquier paso no puede revertirse con certeza, no usar este método: restaurar **B1**.

## Restauración completa

### Restaurar B1 (esquema nuevo, datos previos al ajuste)
1. Detener la app.
2. Guardar respaldo del estado fallido.
3. Restaurar el dump B1 en `transporte`.
4. Verificar `flask db current` y conteos.
5. Revisar y corregir el script.
6. Ejecutar dry-run y aplicar de nuevo.
7. Reiniciar la app.

### Restaurar B0 (estado anterior completo)
1. Detener la app.
2. Desplegar la versión anterior del código (commit/artifact anterior).
3. Restaurar el dump B0.
4. Verificar `flask db current` contra la versión anterior.
5. Ejecutar pruebas de humo: login, dashboard, viajes, CxC, abonos, reportes.
6. Reiniciar la app.
7. Comunicar la reversión.

## Validación posterior a cualquier remediación
- Login y navegación principal sin errores.
- `GET /version` y dashboard.
- Viajes: listado, edición y CxC vigente.
- CxC: monto bruto, retención, comisión, neto, abonos, ajustes y saldo.
- Abonos históricos intactos.
- CxC anuladas sin cambios.
- Totales de retenciones/comisiones por empresa.
- Reportes de ingresos, utilidad y cobrado.
- Suite completa de pruebas.
- Comparación de conteos y sumas contra el respaldo restaurado.

## RPO / RTO
- **RPO:** 0 durante la ventana; la app está detenida y no se aceptan escrituras.
- **RTO objetivo:** restaurar y validar en menos de 60 minutos, dependiendo del tamaño de la BD.
- Si el RTO se supera, mantener la app detenida y comunicar nueva estimación.

## Comunicación
- Avisar a usuarios antes de la ventana.
- Informar inicio, duración estimada y fin.
- Si hay rollback, informar que no se perdió información y que se reintentará en otra ventana.
- No publicar detalles técnicos ni credenciales.

## Prevención
- Probar todo sobre una restauración local de producción.
- Ejecutar dry-run y revisar el CSV de excepciones.
- Aplicar primero a una empresa piloto y validar.
- Mantener lotes pequeños e idempotentes.
- No ejecutar con usuarios conectados.
- No modificar abonos: usar ajustes auditables.
- No tocar CxC anuladas.
- Confirmar que la UI de Empresa ya existe y no se altera; el trabajo de UI es en Viaje, CxC y reportes.

## Responsables
- **Ejecutor:** respaldo, migración, dry-run, aplicación y validación.
- **Revisor:** aprueba el dry-run y las excepciones.
- **Usuario/negocio:** confirma empresas, porcentajes y ventana.
- **Soporte:** reinicio de app y comunicación.
