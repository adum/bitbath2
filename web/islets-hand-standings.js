// Generated from the games that models played by hand by bench/rated.py.
const ISLETS_HAND_STANDINGS = {
  "season": "islets-3-hand",
  "against": "islets-3",
  "date": "2026-12-16",
  "limits": {
    "replies": 8,
    "tokens": 32000,
    "seconds": 600,
    "notes": 2000
  },
  "stages": [
    [
      "supply",
      "forager",
      "naval"
    ],
    [
      "brigantine",
      "armada"
    ],
    [
      "breakwater",
      "trident"
    ],
    [
      "gemini-4-neon-high-8h"
    ]
  ],
  "rows": [
    {
      "player": "gpt-6-3-astra-xhigh-codex-hand",
      "model": "gpt-6.3-astra",
      "effort": "xhigh",
      "provider": "codex",
      "codex": [
        "0.177.4"
      ],
      "rating": 2028,
      "deviation": 158,
      "interval": [
        1790,
        2305
      ],
      "provisional": true,
      "wins": 16,
      "draws": 0,
      "losses": 0,
      "stage": 4,
      "bots": [
        "gpt-6-3-astra-4h"
      ],
      "turns": 382,
      "short": 0,
      "tokens": 2248,
      "seconds": 75.5,
      "dollars": null
    },
    {
      "player": "gpt-6-luna-high-codex-hand",
      "model": "gpt-6-luna",
      "effort": "high",
      "provider": "codex",
      "codex": [
        "0.177.4"
      ],
      "rating": 266,
      "deviation": 207,
      "interval": [
        -85,
        595
      ],
      "provisional": true,
      "wins": 0,
      "draws": 0,
      "losses": 5,
      "stage": 1,
      "bots": [],
      "turns": 619,
      "short": 2,
      "tokens": 1972,
      "seconds": 42.3,
      "dollars": null
    }
  ]
};
if (typeof module !== "undefined") module.exports = ISLETS_HAND_STANDINGS;
