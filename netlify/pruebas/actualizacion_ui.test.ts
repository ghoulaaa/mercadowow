import { test } from "node:test";
import assert from "node:assert/strict";
import { segundosDeEspera, textoEspera } from "../../app/static/actualizacion.js";

test("la espera manual usa Retry-After y admite el dato del cuerpo como respaldo", () => {
  const ahora = Date.parse("2026-12-01T15:00:00Z");
  assert.equal(segundosDeEspera({ segundos: 180 }, "240", ahora), 240);
  assert.equal(segundosDeEspera({ segundos: 180 }, null, ahora), 180);
  assert.equal(segundosDeEspera({}, "Tue, 01 Dec 2026 15:02:00 GMT", ahora), 120);
  assert.equal(segundosDeEspera({}, null, ahora), null);
  assert.equal(segundosDeEspera({ segundos: -1 }, "0", ahora), null);
  assert.equal(segundosDeEspera({ segundos: 999999 }, null, ahora), 86400);
});

test("la cuenta atrás se lee en horas, minutos y segundos", () => {
  assert.equal(textoEspera(180), "3 min");
  assert.equal(textoEspera(125), "2 min 5 s");
  assert.equal(textoEspera(45), "45 s");
  assert.equal(textoEspera(3660), "1 h 1 min");
});
