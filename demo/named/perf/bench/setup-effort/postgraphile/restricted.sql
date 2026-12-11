CREATE ROLE card_analyst;
GRANT SELECT ON taxi_zones, taxi_trips TO card_analyst;
ALTER TABLE taxi_trips ENABLE ROW LEVEL SECURITY;
CREATE POLICY card_only ON taxi_trips FOR SELECT TO card_analyst USING (payment_type = 1);
