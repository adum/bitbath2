/* global BitbathRules */
"use strict";

const BitbathLessons = (() => {
  // Each island has three playable rows. H and E mark the two home cities,
  // C a neutral city, and R a wheat site. The opening orders put the learner
  // exactly one action away from the goal, using ordinary Islets turns.
  const farm = ["~~f..~~", "~~H.R~~", "~h..~~~"];
  const toField = ["T 1", "O M 1 00", "T 2"];
  const crossing = ["~f~~.~~", "~H~~~.~", "~.~~h~~"];
  // The two starting infantry have IDs 1 and 2. Launching the first ship
  // gives it ID 3. Give the passenger a fresh turn after boarding.
  const docked = ["T 1", "O B 0 T", "T 2"];
  const boarded = [...docked, "T 1", "O M 1 0", "T 2"];
  const across = [...boarded, "T 1", "O M 3 00", "T 2"];

  function move(kit, unit, target, aim) {
    const route = kit.reachable(unit).get(kit.world.index(target));
    if (!route) throw new Error("Unreachable tutorial destination for " + unit.type);
    return { target, aim, order: "M " + unit.id + " " + route };
  }

  function attack(kit, unit, title, tip) {
    const [enemy] = kit.targetsInRange(unit);
    return {
      target: enemy.hex, aim: "the blue " + kit.unitType(enemy).name, order: "A " + unit.id + " " + enemy.id,
      result(view) {
        const hit = enemy.hp - (view.units.get(enemy.id)?.hp || 0);
        const counter = unit.hp - (view.units.get(unit.id)?.hp || 0);
        const detail = counter ? "The enemy fought back and your " + kit.unitType(unit).name + " lost " + counter + " HP." : tip;
        return { label: "−" + hit + " HP", title, tip: "You dealt " + hit + " damage. " + detail };
      },
    };
  }

  const lessons = [
    {
      id: "move", name: "Move", title: "Move a unit",
      rows: ["~~.f~~~", "~~H..~~", "~~h.~~~"], start: "I",
      task(kit, unit) {
        return {
          goal: "Get your infantry to the flag in one move.",
          ...move(kit, unit, [3, 2], "the flag"),
          result(view) {
            const moved = view.units.get(unit.id);
            return { label: "Flag reached", title: "You made it!",
              tip: "That move used " + (unit.mp - moved.mp) + " of your " + unit.mp + " movement points. Forests and hills cost more to cross." };
          },
        };
      },
    },
    {
      id: "attack", name: "Attack", title: "Attack an enemy",
      rows: ["~.h.~~~", "~H..E~~", "~f..~~~"], start: "I",
      opening: ["T 1", "O M 1 0", "T 2", "O M 2 3"],
      task(kit, unit) {
        return {
          goal: "Attack the blue infantry on the next hex.",
          ...attack(kit, unit, "Hit landed!", "Your infantry took no damage."),
        };
      },
    },
    {
      id: "capture", name: "Capture", title: "Capture a city",
      rows: ["~~..~~~", "~H.Cf~~", "~~.h~~~"], start: "I",
      opening: ["T 1", "O M 1 00", "T 2", "T 1", "T 2"],
      task(kit, unit) {
        const city = kit.prize(unit);
        return {
          goal: "This neutral city needs " + (kit.world.c.capture_points - city.progress) + " more capture points. Take it with your infantry.",
          button: "Capture now", key: "C", order: "C " + unit.id,
          result() {
            return { label: "Captured", title: "The city is yours!",
              tip: "Leave infantry on a city to gain capture points automatically at the end of each turn." };
          },
        };
      },
    },
    {
      id: "load", name: "Load", title: "Pick up wheat",
      rows: farm, start: "W", opening: toField,
      task(kit, unit) {
        const amount = kit.loadable(unit);
        return {
          goal: "Load all " + amount + " wheat from this field into your wagon.",
          button: "Load " + amount + " wheat", key: "L", order: "L " + unit.id,
          result(view) {
            const wheat = view.units.get(unit.id).wheat;
            return { label: "+" + wheat + " wheat", title: "Wagon loaded!",
              tip: "Your wagon holds " + wheat + " wheat. Bring it back to one of your cities to make bread." };
          },
        };
      },
    },
    {
      id: "deliver", name: "Deliver", title: "Deliver wheat",
      rows: farm, start: "W", opening: [...toField, "T 1", "O L 1", "T 2", "T 1", "O M 1 33"],
      task(kit, unit) {
        const city = kit.view.cityAt(unit.hex);
        return {
          goal: "The wagon is back in your city. Unload its " + unit.wheat + " wheat to make bread.",
          button: "Unload " + kit.unloadable(unit), key: "U", order: "U " + unit.id,
          result(view) {
            const bread = view.cities[city.id].bread;
            return { label: "+" + (bread - city.bread) + " bread", title: "Wheat delivered!",
              tip: "Your city turned " + unit.wheat + " wheat into " + (bread - city.bread) + " bread. You now have " + bread + " bread for units and rations." };
          },
        };
      },
    },
    {
      id: "build", name: "Build", title: "Build a unit",
      rows: ["~f..~~~", "~~.H.~~", "~~.h.~~"], start: "",
      task(kit) {
        const [city] = kit.view.myCities();
        const cost = kit.world.unitTypes.I.cost;
        return {
          goal: "A yellow plus sign means a city can build a unit this turn. Spend " + cost + " of your city’s " + city.bread + " bread on infantry.",
          button: "Infantry", key: "I", order: "B " + city.id + " I",
          result() {
            return { label: "Infantry built", title: "Your army grew!",
              tip: "Each city can build one unit per turn. Your new infantry can move on your next turn." };
          },
        };
      },
    },
    {
      id: "board", name: "Board", title: "Board a transport",
      rows: crossing, start: "I", opening: docked,
      task(kit, unit) {
        const ship = kit.view.myUnits().find(u => kit.unitType(u).transport);
        return {
          goal: "Move your infantry onto the ship beside your city.",
          ...move(kit, unit, ship.hex, "the transport"),
          result() {
            return { label: "Aboard", title: "All aboard!",
              tip: "A transport carries up to " + kit.world.c.passengers_max + " units, including wagons. A unit that boards must wait until next turn to land." };
          },
        };
      },
    },
    {
      id: "sail", name: "Sail", title: "Sail to the island",
      rows: crossing, start: "I", select: "T", opening: boarded,
      task(kit, ship) {
        return {
          goal: "Sail to the flag beside the other island with your infantry aboard.",
          ...move(kit, ship, [3, 2], "the flag"),
          result() {
            return { label: "Arrived", title: "Across the water!",
              tip: "Your ship is next to land. Passengers who boarded on a previous turn can go ashore immediately." };
          },
        };
      },
    },
    {
      id: "land", name: "Land", title: "Land your infantry",
      rows: crossing, start: "I", select: "T", opening: across,
      task(kit, ship) {
        const passengers = kit.view.passengers(ship);
        return {
          goal: "Send the infantry ashore on the new island.",
          landing: true, button: "Land passengers (" + passengers.length + ")",
          ...move(kit, passengers[0], [4, 2], "the blue landing arrow"),
          result() {
            return { label: "Ashore", title: "On dry land!",
              tip: "Your infantry is on the new island. Landing uses its remaining movement, but it can still attack or capture a city." };
          },
        };
      },
    },
    {
      id: "galley", name: "Galley", title: "Bombard the coast",
      rows: ["~f~~.h~", "~H~~.E~", "~.~~.f~"], start: "", select: "G",
      // Each side builds one unit. Bring them to opposite sides of the shoreline.
      opening: ["T 1", "O B 0 G", "T 2", "O B 1 I", "T 1", "O M 1 0", "T 2", "O M 2 3"],
      task(kit, ship) {
        return {
          goal: "Galleys can attack land units on adjacent hexes. Hit the blue infantry on the shore.",
          ...attack(kit, ship, "Direct hit!", "Infantry can’t hit ships, so your galley took no damage."),
        };
      },
    },
    {
      id: "archer", name: "Archer", title: "Shoot from shore",
      rows: ["~f~~.h~", "~H.~~E.", "~.~~.f~"], start: "", select: "A",
      // The blue port launches west. Leave a water hex between the archer and the ship.
      opening: ["T 1", "O B 0 A", "T 2", "O B 1 G", "T 1", "O M 1 0", "T 2"],
      task(kit, archer) {
        return {
          goal: "Archers are the only land units that can hit ships. Shoot the blue galley two hexes away.",
          ...attack(kit, archer, "Galley hit!", "Archers can hit galleys and transports exactly two hexes away. Leave one hex between you and the ship."),
        };
      },
    },
  ];

  function setup(lesson, rules) {
    const rows = ["~~~~~~~", ...lesson.rows, "~~~~~~~", "~~~~~~~"];
    // The referee requires an opposing home. Keep it off the practice
    // island and out of sight except when learning to attack.
    if (!rows.some(row => row.includes("E"))) rows[5] = "~~~~~~E";
    const lines = ["MAP 7 6", ...rows.map(row => "ROW " + row.replace(/[HE]/g, "C"))];
    const owners = { C: 0, H: 1, E: 2 };
    let cities = 0, sites = 0;
    rows.forEach((row, r) => {
      for (let col = 0; col < row.length; col++) {
        const hex = (col - Math.floor(r / 2)) + " " + r;
        const ch = row[col];
        if (ch in owners) lines.push("CITY " + cities++ + " " + hex + " " + owners[ch]);
        if (ch === "R") lines.push("SITE " + sites++ + " " + hex + " 0 30 850");
      }
    });
    return [...lines, ...rules, "START " + lesson.start];
  }

  function trainer(engine) {
    // Take the same terrain, units, damage and rules as Play Islets. The
    // referee derives map size, site and city counts from our custom rows.
    const rules = engine.setup(BitbathRules.islets + "\nseed = 42")
      .filter(line => /^(TERRAIN|UNITTYPE|DAMAGE|RULE) /.test(line));
    return function begin(lesson) {
      // Use the same turn records as a resumed local game. The final
      // turn is open for the learner, with no orders given yet.
      const turns = [];
      for (const line of [...(lesson.opening || []), "T 1"]) {
        if (line.startsWith("T ")) turns.push({ type: "turn", player: Number(line.slice(2)),
          round: 1 + Math.floor(turns.length / 2), orders: [], rejected: 0, used_ms: 0 });
        else turns.at(-1).orders.push(line.slice(2));
      }
      const header = { type: "header", ...engine.versions(), map: "Islets", setup: setup(lesson, rules),
        players: [{ name: "You" }, { name: "Opponent" }] };
      return { header, turns };
    };
  }

  function objective(lesson, kit) {
    const unit = kit.view.myUnits().find(u => u.type === (lesson.select || lesson.start));
    return { ...lesson.task(kit, unit), unitId: unit?.id, origin: (unit || kit.view.myCities()[0]).hex,
      piece: unit ? kit.unitType(unit).name : "city" };
  }

  return { lessons, trainer, objective };
})();
