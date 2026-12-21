CREATE TABLE `bot_rating_changes` (
	`id` integer PRIMARY KEY NOT NULL,
	`league` text NOT NULL,
	`bot` text NOT NULL,
	`rated_at` integer NOT NULL,
	`rating` real NOT NULL,
	`rating_low` real,
	`rating_high` real
);
--> statement-breakpoint
CREATE INDEX `bot_rating_history` ON `bot_rating_changes` (`league`,`bot`,`id`);
--> statement-breakpoint
-- Capture publications atomically, whether sent by a runner or published
-- with replays in SQL. Retries and timing/name edits do not move the chart.
CREATE TRIGGER league_rating_insert AFTER INSERT ON league_players
WHEN NEW.type IN ('code', 'agent')
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES (NEW.league, NEW.bot, CAST(unixepoch('subsec') * 1000 AS INTEGER), NEW.rating, NEW.rating_low, NEW.rating_high);
END;
--> statement-breakpoint
CREATE TRIGGER league_rating_update AFTER UPDATE OF rating, rating_low, rating_high ON league_players
WHEN NEW.type IN ('code', 'agent') AND
    (NEW.rating IS NOT OLD.rating OR NEW.rating_low IS NOT OLD.rating_low OR NEW.rating_high IS NOT OLD.rating_high)
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES (NEW.league, NEW.bot, CAST(unixepoch('subsec') * 1000 AS INTEGER), NEW.rating, NEW.rating_low, NEW.rating_high);
END;
--> statement-breakpoint
CREATE TRIGGER upload_rating_update AFTER UPDATE OF rating, rating_low, rating_high, status ON uploads
WHEN NEW.status = 'rated' AND NEW.rating IS NOT NULL AND
    (OLD.status != 'rated' OR NEW.rating IS NOT OLD.rating OR NEW.rating_low IS NOT OLD.rating_low OR NEW.rating_high IS NOT OLD.rating_high)
BEGIN
  INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
  VALUES ('fast', NEW.guest, NEW.rated_at, NEW.rating, NEW.rating_low, NEW.rating_high);
END;

--> statement-breakpoint
-- Replay summaries for 0012 and 0013, verified against rating-model.mjs in
-- arena.test.mjs. Keep rating order even when matches ran concurrently.
-- Only Riptide's 48 calibration games changed its estimate.
WITH opening (bot, played, elo, low, high) AS (VALUES
  ('riptide', 1797754557000, 1503, 1030, 1945),
  ('riptide', 1797755494000, 1723, 1360, 2085),
  ('riptide', 1797756602000, 1831, 1525, 2155),
  ('riptide', 1797757386000, 1897, 1615, 2205),
  ('riptide', 1797758300000, 1944, 1680, 2240),
  ('riptide', 1797759450000, 1845, 1615, 2090),
  ('riptide', 1797760784000, 1883, 1665, 2120),
  ('riptide', 1797761652000, 1818, 1620, 2025),
  ('riptide', 1797763185000, 1849, 1660, 2050),
  ('riptide', 1797763986000, 1876, 1690, 2075),
  ('riptide', 1797764301000, 1888, 1705, 2085),
  ('riptide', 1797764396000, 1904, 1730, 2100),
  ('riptide', 1797765496000, 1924, 1750, 2115),
  ('riptide', 1797765659000, 1932, 1760, 2120),
  ('riptide', 1797765858000, 1945, 1775, 2130),
  ('riptide', 1797766854000, 1960, 1795, 2145),
  ('riptide', 1797766931000, 1967, 1800, 2150),
  ('riptide', 1797767094000, 1973, 1810, 2155),
  ('riptide', 1797767358000, 1983, 1820, 2165),
  ('riptide', 1797767390000, 1992, 1830, 2175),
  ('riptide', 1797767743000, 2003, 1845, 2185),
  ('riptide', 1797768201000, 2008, 1850, 2190),
  ('riptide', 1797768588000, 2016, 1860, 2195),
  ('riptide', 1797768787000, 2026, 1870, 2205),
  ('riptide', 1797769810000, 2030, 1875, 2210),
  ('riptide', 1797769814000, 2035, 1880, 2210),
  ('riptide', 1797769835000, 2044, 1890, 2220),
  ('riptide', 1797770011000, 2050, 1895, 2225),
  ('riptide', 1797770343000, 2056, 1900, 2230),
  ('riptide', 1797770568000, 2063, 1910, 2240),
  ('riptide', 1797771172000, 2067, 1915, 2240),
  ('riptide', 1797771810000, 2072, 1920, 2245),
  ('riptide', 1797772801000, 2075, 1925, 2250),
  ('riptide', 1797773018000, 2079, 1925, 2250),
  ('riptide', 1797773048000, 2084, 1930, 2255),
  ('riptide', 1797773277000, 2088, 1940, 2260),
  ('riptide', 1797774413000, 2091, 1940, 2265),
  ('riptide', 1797774853000, 2096, 1945, 2270),
  ('riptide', 1797775311000, 2099, 1950, 2270),
  ('riptide', 1797775983000, 2103, 1955, 2275),
  ('riptide', 1797776108000, 2106, 1955, 2275),
  ('riptide', 1797776465000, 2110, 1960, 2280),
  ('riptide', 1797777594000, 2112, 1965, 2285),
  ('riptide', 1797778155000, 2116, 1970, 2285),
  ('riptide', 1797778325000, 2119, 1970, 2290),
  ('riptide', 1797778820000, 2123, 1975, 2295),
  ('riptide', 1797781268000, 2125, 1975, 2295),
  ('riptide', 1797782282000, 2129, 1980, 2300),
  ('deepwater', 1797754550000, 994, 425, 1560),
  ('deepwater', 1797757907000, 989, 420, 1545),
  ('deepwater', 1797760073000, 985, 420, 1535),
  ('deepwater', 1797761173000, 981, 420, 1525),
  ('deepwater', 1797762945000, 977, 420, 1515),
  ('deepwater', 1797763676000, 974, 415, 1505),
  ('deepwater', 1797764573000, 971, 415, 1500),
  ('deepwater', 1797765253000, 1461, 1015, 1830),
  ('deepwater', 1797766085000, 1450, 1010, 1815),
  ('deepwater', 1797767642000, 1439, 1005, 1800),
  ('deepwater', 1797768499000, 1430, 995, 1790),
  ('deepwater', 1797769151000, 1422, 990, 1775),
  ('deepwater', 1797771086000, 1414, 985, 1765),
  ('deepwater', 1797772914000, 1406, 985, 1755),
  ('deepwater', 1797775074000, 1399, 980, 1745),
  ('deepwater', 1797777276000, 1393, 975, 1735),
  ('deepwater', 1797833969000, 1324, 925, 1660),
  ('deepwater', 1797833969000, 1496, 1200, 1750),
  ('deepwater', 1797833969000, 1575, 1335, 1790),
  ('deepwater', 1797833969000, 1633, 1425, 1825),
  ('deepwater', 1797833969000, 1681, 1495, 1855),
  ('deepwater', 1797833969000, 1718, 1545, 1880),
  ('deepwater', 1797834790000, 1679, 1510, 1840),
  ('deepwater', 1797833969000, 1706, 1545, 1860),
  ('deepwater', 1797834737000, 1723, 1570, 1870),
  ('deepwater', 1797833969000, 1742, 1595, 1885),
  ('deepwater', 1797833969000, 1763, 1620, 1900),
  ('deepwater', 1797833969000, 1781, 1645, 1915),
  ('fathom', 1797754962000, 994, 425, 1560),
  ('fathom', 1797756072000, 989, 420, 1545),
  ('fathom', 1797757381000, 985, 420, 1535),
  ('fathom', 1797758353000, 981, 420, 1525),
  ('fathom', 1797760252000, 977, 420, 1515),
  ('fathom', 1797761685000, 974, 415, 1505),
  ('fathom', 1797762602000, 1473, 1025, 1850),
  ('fathom', 1797763105000, 1461, 1015, 1830),
  ('fathom', 1797764624000, 1450, 1010, 1815),
  ('fathom', 1797765591000, 1439, 1005, 1800),
  ('fathom', 1797766241000, 1430, 995, 1790),
  ('fathom', 1797767549000, 1422, 990, 1775),
  ('fathom', 1797769476000, 1414, 985, 1765),
  ('fathom', 1797771038000, 1406, 985, 1755),
  ('fathom', 1797772809000, 1399, 980, 1745),
  ('fathom', 1797774813000, 1393, 975, 1735),
  ('fathom', 1797835628000, 1545, 1245, 1800),
  ('fathom', 1797835097000, 1630, 1385, 1845),
  ('fathom', 1797835560000, 1674, 1460, 1865),
  ('fathom', 1797835080000, 1712, 1520, 1890),
  ('fathom', 1797834880000, 1747, 1570, 1910),
  ('fathom', 1797834895000, 1718, 1545, 1880),
  ('fathom', 1797835772000, 1736, 1570, 1890),
  ('fathom', 1797835362000, 1757, 1600, 1905),
  ('fathom', 1797835662000, 1770, 1620, 1915),
  ('fathom', 1797835355000, 1786, 1645, 1925),
  ('fathom', 1797834988000, 1804, 1665, 1940),
  ('fathom', 1797835007000, 1781, 1645, 1915),
  ('deepwater', 1797833969000, 1764, 1630, 1895),
  ('fathom', 1797833969000, 1799, 1665, 1930),
  ('fathom', 1797833969000, 1814, 1680, 1945),
  ('deepwater', 1797833969000, 1748, 1615, 1880),
  ('deepwater', 1797833969000, 1768, 1635, 1900),
  ('fathom', 1797833969000, 1794, 1665, 1925),
  ('fathom', 1797833969000, 1776, 1645, 1910),
  ('deepwater', 1797833969000, 1786, 1655, 1920)
)
INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
SELECT 'minute', bot, played, elo, low, high FROM opening;
--> statement-breakpoint
-- For other existing competitors only the latest publication is known.
INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
SELECT league, bot, CAST(unixepoch('subsec') * 1000 AS INTEGER), rating, rating_low, rating_high
FROM league_players p WHERE type IN ('code', 'agent') AND NOT EXISTS (
  SELECT 1 FROM bot_rating_changes r WHERE r.league=p.league AND r.bot=p.bot
    AND r.id=(SELECT MAX(id) FROM bot_rating_changes WHERE league=p.league AND bot=p.bot)
    AND r.rating=p.rating AND r.rating_low IS p.rating_low AND r.rating_high IS p.rating_high
);
--> statement-breakpoint
INSERT INTO bot_rating_changes (league, bot, rated_at, rating, rating_low, rating_high)
SELECT 'fast', guest, rated_at, rating, rating_low, rating_high FROM uploads
WHERE status='rated' AND rating IS NOT NULL AND rated_at IS NOT NULL;
