// Generated from offline agent games by bench/rated.py.
const ISLETS_AGENT_STANDINGS = {
  "season": "islets-3-agent",
  "against": "islets-3",
  "date": "2026-12-17",
  "limits": {
    "replies": 30,
    "tokens": 96000,
    "seconds": 1800,
    "notes": 8000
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
      "player": "agent-astra",
      "model": "gpt-6.3-astra",
      "effort": "xhigh",
      "provider": "codex",
      "codex": [
        "0.177.4"
      ],
      "agent": "astra",
      "rating": 2183,
      "deviation": 142,
      "interval": [
        1975,
        2435
      ],
      "provisional": false,
      "wins": 19,
      "draws": 0,
      "losses": 0,
      "stage": 1,
      "bots": [],
      "turns": 334,
      "short": 0,
      "tokens": 2022,
      "seconds": 68.8,
      "dollars": null
    }
  ]
};
if (typeof module !== "undefined") module.exports = ISLETS_AGENT_STANDINGS;
