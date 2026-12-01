// Búsquedas del mercado guardadas en este navegador. No contienen precios ni resultados.
export const MAX_BUSQUEDAS = 20;

export function normalizarBusquedas(valor) {
  if (!Array.isArray(valor)) return [];
  return valor.filter((b) => b && typeof b.id === "string" && typeof b.nombre === "string"
    && typeof b.mercado === "string" && b.estado && typeof b.estado === "object"
    && b.nombre.trim() && b.nombre.length <= 40).slice(0, MAX_BUSQUEDAS);
}

export function busquedasDeMercado(lista, mercado) {
  return normalizarBusquedas(lista).filter((b) => b.mercado === mercado);
}

export function guardarBusqueda(lista, { nombre, mercado, estado, id }) {
  const actual = normalizarBusquedas(lista);
  const limpio = String(nombre ?? "").trim().replace(/\s+/g, " ");
  if (limpio.length < 2 || limpio.length > 40) throw new Error("Usa un nombre de 2 a 40 caracteres.");
  if (!mercado || !estado || typeof estado !== "object") throw new Error("Selecciona un mercado antes de guardar.");
  if (actual.some((b) => b.mercado === mercado && b.nombre.toLocaleLowerCase("es") === limpio.toLocaleLowerCase("es"))) {
    throw new Error("Ya hay una búsqueda con ese nombre en este mercado.");
  }
  if (actual.length >= MAX_BUSQUEDAS) throw new Error(`Puedes guardar hasta ${MAX_BUSQUEDAS} búsquedas. Elimina una para continuar.`);
  return [...actual, { id: id ?? crypto.randomUUID(), nombre: limpio, mercado, estado }];
}

export function eliminarBusqueda(lista, id, mercado) {
  return normalizarBusquedas(lista).filter((b) => b.id !== id || b.mercado !== mercado);
}
