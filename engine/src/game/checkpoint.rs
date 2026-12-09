//! Private server save format. Static map and rules come from the replay header.
use super::{Game, Hex, Unit};

type UnitRow = (u32, u8, usize, i32, i32, u32, u32, [bool; 4], [u32; 5]);
type CityRow = (u8, u8, u32, bool, u32);
type Save = (
    u8,
    u32,
    u8,
    u32,
    [u32; 3],
    Vec<UnitRow>,
    Vec<CityRow>,
    Vec<u32>,
    Vec<bool>,
    Vec<Vec<u32>>,
    [Vec<String>; 3],
    bool,
);

impl Game {
    /// Save an unfinished game, including fog, activity and pending notifications.
    pub fn checkpoint(&self) -> String {
        let units: Vec<UnitRow> = self
            .units
            .iter()
            .map(|u| {
                (
                    u.id,
                    u.owner,
                    u.ty,
                    u.hex.q,
                    u.hex.r,
                    u.hp,
                    u.mp,
                    [u.acted, u.moved, u.fresh, u.attacked],
                    [u.fort, u.rations, u.wheat, u.bread, u.carrier],
                )
            })
            .collect();
        let cities: Vec<CityRow> = self
            .cities
            .iter()
            .map(|c| (c.owner, c.capturer, c.progress, c.built, c.bread))
            .collect();
        let wheat: Vec<_> = self.sites.iter().map(|s| s.wheat).collect();
        serde_json::to_string(&(
            1,
            self.round,
            self.player,
            self.next_unit_id,
            self.gold,
            units,
            cities,
            wheat,
            &self.visible,
            &self.occupants,
            &self.logs,
            self.turn_over,
        ))
        .unwrap()
    }

    /// Restore into a fresh instance made from the same setup.
    pub fn restore_checkpoint(&mut self, data: &str) -> Result<(), String> {
        let (version, round, player, next_id, gold, units, cities, wheat, visible, occupants, logs, over): Save =
            serde_json::from_str(data).map_err(|e| e.to_string())?;
        if version != 1
            || cities.len() != self.cities.len()
            || wheat.len() != self.sites.len()
            || visible.len() != self.map.len()
            || occupants.len() != self.map.len()
        {
            return Err("incompatible game checkpoint".into());
        }
        self.round = round;
        self.player = player;
        self.next_unit_id = next_id;
        self.gold = gold;
        self.units = units
            .into_iter()
            .map(
                |(
                    id,
                    owner,
                    ty,
                    q,
                    r,
                    hp,
                    mp,
                    [acted, moved, fresh, attacked],
                    [fort, rations, wheat, bread, carrier],
                )| Unit {
                    id,
                    owner,
                    ty,
                    hex: Hex::new(q, r),
                    hp,
                    mp,
                    acted,
                    moved,
                    fresh,
                    attacked,
                    fort,
                    rations,
                    wheat,
                    bread,
                    carrier,
                },
            )
            .collect();
        for (c, state) in self.cities.iter_mut().zip(cities) {
            (c.owner, c.capturer, c.progress, c.built, c.bread) = state;
        }
        for (s, w) in self.sites.iter_mut().zip(wheat) {
            s.wheat = w;
        }
        self.visible = visible;
        self.occupants = occupants;
        self.logs = logs;
        self.turn_over = over;
        Ok(())
    }
}
