/** Lee el tiempo de espera que informa la API, incluido Retry-After en segundos o fecha HTTP. */
export function segundosDeEspera(datos, retryAfter, ahora = Date.now()) {
  const cabecera = String(retryAfter ?? "").trim();
  let segundos = null;
  if (cabecera && /^\d+(?:\.\d+)?$/.test(cabecera)) segundos = Number(cabecera);
  else if (cabecera) {
    const fecha = Date.parse(cabecera);
    if (Number.isFinite(fecha)) segundos = (fecha - ahora) / 1000;
  }
  if (!(segundos > 0)) segundos = Number(datos?.segundos);
  return Number.isFinite(segundos) && segundos > 0 ? Math.min(86400, Math.ceil(segundos)) : null;
}

export function textoEspera(segundos) {
  const total = Math.max(0, Math.ceil(segundos));
  const horas = Math.floor(total / 3600), minutos = Math.floor((total % 3600) / 60), resto = total % 60;
  if (horas) return `${horas} h${minutos ? ` ${minutos} min` : ""}`;
  if (minutos) return `${minutos} min${resto ? ` ${resto} s` : ""}`;
  return `${resto} s`;
}
