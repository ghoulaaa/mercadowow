# Renovación de MercadoWoW

Estudio inicial: 2026-12-01. Esta lista combina inspección del checkout actual con pruebas manuales de la aplicación local conectada a los datos del proyecto. Los fallos marcados como **confirmados** se observaron; los demás requieren medición antes de cambiar el comportamiento.

Prioridad expresada por el usuario para los siguientes ciclos: **encontrar gangas y objetos disponibles**.

## Mapa de la aplicación

- El cliente es una aplicación de una página en `app/static/`: Mercado, ficha del objeto, Recetas, Oportunidades, Sniper e Informes comparten estado y navegación por `#/...`.
- La instancia local usa FastAPI (`app/main.py`); Netlify y Vercel comparten `netlify/lib/api.ts`. Las consultas y tareas de datos viven en las migraciones SQL y en `supabase/functions/actualizar-mercado/`.
- El menú lateral mezcla navegación, mercado/facción, categorías, profesiones, filtros y opciones de datos. En una pantalla estrecha pasa a ser un panel superpuesto largo.

## Recorrido observado

| Ruta | Resultado local |
| --- | --- |
| `#/` Mercado | Abre; la primera página por nombre tenía 14 ID sin ficha entre 100 filas. Dos consultas sin filtros tardaron 10,4 s y 8,5 s. |
| `#/objeto/6370` | Abre la ficha con precio, disponibilidad e historial. |
| `#/fabricacion` | Abre Recetas; muestra esqueleto durante la carga. |
| `#/oportunidades` | Abre; las tarjetas quedaban comprimidas en dos columnas a 703 px. |
| `#/sniper` | Abre con datos; antes del cambio el área quedaba vacía mientras cargaba. |
| `#/informes` | Abre; antes del cambio el área quedaba vacía mientras cargaba. El historial muestra fallos reales de generación por timeout. |

Las cifras de tiempo son muestras individuales de esta sesión local, no percentiles de producción. Las métricas de `pg_stat_statements` son acumuladas y `sniper_historial` sirve tanto a Sniper como a Informes; no atribuyen cada ejecución al fallo concreto del informe.

## Backlog priorizado

| ID | Prioridad | Estado | Problema y evidencia | Resultado verificable |
| --- | --- | --- | --- | --- |
| R01 | P0 | Migración preparada, pendiente de aplicar | **Confirmado:** el historial de Informes muestra fallos repetidos `canceling statement due to statement timeout` el 2026-12-01. `price_hourly` tiene ~4,2 millones de filas. En `pg_stat_statements`, la llamada dominante a `sniper_historial` acumula 798 ejecuciones con media de 84,9 s y máximo de 119,8 s; la consulta hacía cinco agregaciones correlacionadas por cada ID. | Aplicar la migración 0054, medir el tiempo real de Sniper e Informes y comprobar un ciclo automático completo sin timeout ni duplicados. |
| R02 | P0 | En diagnóstico | El usuario informa que varias páginas se caen. En el recorrido local Mercado, ficha, Recetas, Oportunidades, Sniper e Informes abrieron; el fallo de Informes sí quedó confirmado. | Registrar ruta, respuesta HTTP, error visible y tiempo de carga en cada despliegue afectado; añadir una prueba de humo de las rutas y corregir cada fallo reproducible. |
| R03 | P1 | Hecho, ciclo 1 | **Confirmado:** en móvil, al elegir una sección desde el lateral, el panel seguía tapando la página. | El panel se cierra al elegir una ruta, incluso si se elige la ruta actual; `aria-expanded` vuelve a `false`. |
| R04 | P1 | Hecho, ciclo 1 | **Confirmado:** Sniper e Informes muestran un área vacía mientras esperan `/api/sniper` y `/api/informes`. Si falla la petición, no hay control directo para reintentar. | Ambas vistas muestran carga, exponen `aria-busy`, presentan error visible y permiten reintento. |
| R05 | P1 | Hecho, ciclo 1 | **Confirmado:** Oportunidades usa dos columnas de tarjetas demasiado estrechas en una vista de 703 px. | Hasta 760 px, cada tarjeta ocupa una columna y los importes se pueden leer sin comprimirlos. |
| R06 | P1 | Hecho, ciclo 1 | **Confirmado:** Informes muestra el error SQL `statement timeout` tal cual en aviso e historial. | El aviso explica que la consulta tardó demasiado y que el informe no se completó; el diagnóstico técnico queda para registros del servidor. |
| R07 | P1 | Hecho, ciclo 2 | **Confirmado:** el orden inicial por nombre mostró 14 `#ID` entre los primeros 100 objetos; 65 de esos 100 tenían ofertas. El orden por disponibilidad mostró 100 con ofertas y ninguno con nombre `#ID`. | La primera página abre por disponibilidad; el orden por nombre y la búsqueda siguen accesibles, incluidos los ID sin ficha. |
| R08 | P1 | En curso | **Confirmado:** el lateral incluye demasiadas secciones y obligaba a recorrer categorías largas antes de los filtros de mercado. El árbol ahora empieza plegado y el menú se puede cerrar con Escape. El nuevo acceso rápido permite activar ofertas, gangas y precio bajo NPC sobre la tabla. | Completar la separación entre filtros frecuentes y opciones avanzadas; comprobar que los filtros activos y su limpieza se entienden en móvil y escritorio. |
| R09 | P1 | En curso | **Confirmado:** hay pantallas que muestran datos de distintos escaneos. La tabla ahora muestra proveedor y antigüedad de los precios y, si corresponde, de la disponibilidad de AHledger. | Llevar esta claridad a las demás vistas y distinguir dato ausente de cero junto a cada cifra. |
| R10 | P1 | En curso, ciclo 7 | La ficha ya tiene jerarquía de terminal de mercado: objeto y compra mínima arriba, historial amplio, referencias, estado actual, escaneos recientes y acceso a listas y alertas. Se comprobó la maqueta en escritorio y móvil con datos de ejemplo; falta validación con datos reales y usuarios. | Comprobar que encontrar precio, disponibilidad y tendencia requiere menos pasos en móvil y escritorio; ajustar la vista con datos reales de varios estados. |
| R11 | P2 | Pendiente | Los errores de API tienen mensajes y salidas diferentes según la vista; algunos incluyen detalles de servidor. | Patrón común de carga, vacío, error, reintento y conservación de datos anteriores, con mensajes que indiquen el siguiente paso. |
| R12 | P1 | Pendiente | **Confirmado en una muestra local:** dos peticiones sin filtros a `/api/mercado` tardaron 10,4 s y 8,5 s. Aún no hay p50/p95 ni comparación por endpoint. | Medir p50/p95 y volumen de `/api/mercado`, `/api/recetas`, `/api/sniper`, `/api/informes`; optimizar el cuello de botella medido. |
| R13 | P1 | Hecho, ciclo 5 | Solo se recordaba una combinación de filtros; para repetir varias búsquedas de gangas había que reconstruirlas a mano. Ahora se guardan hasta 20 búsquedas con nombre en este navegador, separadas por mercado; la lista muestra filtros y orden, permite aplicarlas o eliminarlas y consulta precios actuales al abrirlas. | Guardar varias vistas con nombre por mercado, recuperarlas en dos pasos y mostrar qué filtros aplican. Verificado en móvil y escritorio, incluida persistencia tras recarga. |
| R14 | P2 | Pendiente | La ficha muestra la historia de un objeto cada vez; comparar dos candidatos exige alternar entre fichas y recordar cifras. | Comparar dos objetos del mismo mercado y fuente en una escala temporal común, con sus datos ausentes marcados. |
| R15 | P1 | Hecho, ciclo 6 | **Confirmado en el código:** `/api/actualizar` responde 429 durante la espera de cinco minutos entre intentos, incluidos los automáticos. El botón volvía a habilitarse a los diez segundos y solo mostraba un error genérico. | El API comunica `Retry-After`; el cliente explica la espera, muestra una cuenta regresiva por mercado y mantiene deshabilitado el botón incluso tras recargar. La petición aceptada activa la vigilancia de nuevos datos. |
| R16 | P2 | Pendiente de fuente | La referencia visual muestra profundidad de mercado por precio y lote. Las fuentes actuales publican escaneos agregados, no las subastas individuales; mostrar una tabla de lotes inventaría datos. | Si se incorpora una fuente con lotes individuales, mostrar precio, cantidad y acumulado por nivel; conservar por ahora la tabla de escaneos con su alcance explícito. |

## Ciclos de trabajo

1. **Ciclo 1: recuperar control y visibilidad.** Cerrar el lateral al navegar, hacer visibles carga y error, permitir reintento y mejorar lectura de tarjetas. Verificar en navegador y ejecutar las pruebas pertinentes.
2. **Ciclo 2: datos útiles desde la primera pantalla.** Comparar órdenes de la primera página, abrir con objetos disponibles y comprobar que la búsqueda del catálogo completo sigue funcionando. Se confirmó que buscar el ID `216483` lo encuentra aunque carezca de ficha.
3. **Ciclo 3: fiabilidad de Informes.** Se preparó la migración 0054 para agrupar el historial una vez por objeto y se comparó su resultado con la función anterior en una base de prueba. Queda aplicarla en Supabase con autorización, medir el tiempo real y verificar la generación automática.
4. **Ciclos siguientes: filtros y jerarquía visual.** Resolver R08–R12 según impacto observado, con una comprobación móvil y de escritorio por ciclo.
5. **Ciclo 4: encontrar oportunidades y leer tendencias.** Añadir filtros rápidos visibles, preservar el orden anterior al entrar y salir de oportunidades, mostrar fuente y antigüedad cerca de la tabla, resumir los precios observados en el gráfico de la ficha y dar a las gangas tarjetas legibles en móvil.
6. **Ciclo 5: repetir búsquedas útiles.** Guardar filtros y orden con nombre por mercado en el navegador, mostrar el alcance de cada búsqueda antes de aplicarla y recuperar los filtros con precios actuales. Comprobado con guardar, cambiar filtros, abrir, recargar y eliminar una búsqueda de prueba.
7. **Ciclo 6: aclarar la actualización manual.** Evitar reintentos mientras el servidor pide esperar y mostrar cuándo podrá volver a solicitarse la actualización de precios. Verificar la respuesta 429 y su cabecera en ambos servidores y la cuenta regresiva del cliente.
8. **Ciclo 7: ficha como terminal de mercado.** Reorganizar la vista de objeto según la referencia: gráfico como pieza principal, lectura rápida de precio y disponibilidad, escaneos recientes y alertas. Verificado con datos de ejemplo en el servidor local; queda revisar estados reales y resolver R16 cuando exista fuente por lote.

El estado «Hecho» indica cambio implementado en este checkout; no implica despliegue ni corrección de los datos del servidor.
