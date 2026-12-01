-- Calcula las tres medianas y los dos recuentos en una sola agrupación por objeto.
-- La versión anterior recorría cinco veces el mismo conjunto de hasta 30 días por cada ID pedido.
-- Mantiene entradas con recuentos cero para los ID sin historial y la URL de Wowhead si existe.
create or replace function sniper_historial(p_market_key text, p_ids integer[], p_now timestamptz default now())
returns jsonb language sql stable as $$
  with m as (select id, game_type from markets where key = p_market_key),
  ids as (select distinct x.item_id from unnest(p_ids) as x(item_id)),
  hist as (
    select ph.item_id,
           round(percentile_cont(0.5) within group (order by ph.min_buyout)
             filter (where ph.hour > p_now - interval '24 hours'))::bigint as m24,
           round(percentile_cont(0.5) within group (order by ph.min_buyout)
             filter (where ph.hour > p_now - interval '7 days'))::bigint as m7,
           round(percentile_cont(0.5) within group (order by ph.min_buyout))::bigint as m30,
           count(*) filter (where ph.hour > p_now - interval '7 days') as n7,
           count(*) as n30
      from price_hourly ph join m on m.id = ph.market_id
     where ph.item_id = any(p_ids) and ph.min_buyout is not null
       and ph.hour > p_now - interval '30 days'
     group by ph.item_id
  )
  select coalesce(jsonb_object_agg(i.item_id::text, jsonb_strip_nulls(jsonb_build_object(
           'm24', h.m24, 'm7', h.m7, 'm30', h.m30,
           'n7', coalesce(h.n7, 0), 'n30', coalesce(h.n30, 0), 'wh', c.wowhead_url))), '{}'::jsonb)
    from ids i left join m on true left join hist h on h.item_id = i.item_id
               left join catalogo c on c.game_type = m.game_type and c.item_id = i.item_id
$$;

revoke all on function sniper_historial(text, integer[], timestamptz) from public, anon, authenticated;
