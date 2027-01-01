-- REQ-2006: visits to the live demos over the last 30 days, by demo and by the link that brought
-- them, and how many ran a query (provisa/api/demo_visits.py). Read by scripts/demo-visits.sh.
SELECT demo,
       came_from,
       count(*) AS visits,
       count(queried_at) AS ran_a_query,
       max(opened_at) AS latest
  FROM public.demo_visits
 WHERE opened_at >= now() - interval '30 days'
 GROUP BY demo, came_from
 ORDER BY visits DESC, demo, came_from;
