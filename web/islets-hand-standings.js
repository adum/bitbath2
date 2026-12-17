// Generated from the games that models played by hand by bench/rated.py.
const ISLETS_HAND_STANDINGS = {
  "season": "islets-3-hand",
  "against": "islets-3",
  "date": "2026-12-17",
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
      "gemini-4-neon-high-8h",
      "bitbath-mcts-v1"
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
      "rating": 2091,
      "deviation": 153,
      "interval": [
        1860,
        2360
      ],
      "provisional": true,
      "wins": 18,
      "draws": 0,
      "losses": 0,
      "stage": 4,
      "bots": [
        "gpt-6-3-astra-4h"
      ],
      "turns": 442,
      "short": 0,
      "tokens": 2243,
      "seconds": 76.1,
      "dollars": null
    },
    {
      "player": "claude-opus-5-5-xhigh-cc-hand",
      "model": "claude-opus-5-5",
      "effort": "xhigh",
      "provider": "claude-code",
      "claude-code": [
        "2.1.325"
      ],
      "rating": 1977,
      "deviation": 130,
      "interval": [
        1775,
        2200
      ],
      "provisional": false,
      "wins": 17,
      "draws": 0,
      "losses": 1,
      "stage": 4,
      "bots": [
        "claude-opus-5-5",
        "claude-opus-5-5-4h"
      ],
      "turns": 592,
      "short": 0,
      "tokens": 7063,
      "seconds": 67.5,
      "dollars": null
    },
    {
      "player": "claude-haiku-5-5-xhigh-cc-hand",
      "model": "claude-haiku-5-5",
      "effort": "xhigh",
      "provider": "claude-code",
      "claude-code": [
        "2.1.325"
      ],
      "rating": 1238,
      "deviation": 153,
      "interval": [
        990,
        1490
      ],
      "provisional": true,
      "wins": 7,
      "draws": 0,
      "losses": 3,
      "stage": 2,
      "bots": [],
      "turns": 412,
      "short": 36,
      "tokens": 17975,
      "seconds": 82.6,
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
