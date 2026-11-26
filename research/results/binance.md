## Robustness: Binance 1-second spot as model input (2026-10-26 01:15:00 to 2026-11-25 23:45:00 UTC, 2939 windows x 4 assets; no parameters re-tuned)

| minutes | n | logloss market mid | logloss Binance-1s model | logloss Coinbase-1m model | b (Binance model) | se | b (Coinbase model) | se  |
|---|---|---|---|---|---|---|---|---|
| m 1-4 (11-14 min left) | 47024 | 0.6184 | 0.6253 | 0.6239 | -0.1852 | 0.1184 | 0.0013 | 0.1153 |
| m 5-9 (6-10 min left) | 58780 | 0.4917 | 0.4984 | 0.4965 | -0.0224 | 0.0929 | 0.1510 | 0.0908 |
| m 10-13 (2-5 min left) | 47024 | 0.2975 | 0.3059 | 0.3022 | 0.0102 | 0.0689 | 0.2125 | 0.0714 |
| m 14 (1 min left) | 11756 | 0.1098 | 0.1227 | 0.1168 | 0.0560 | 0.0545 | 0.1632 | 0.0671 |
| all | 164584 | 0.4451 | 0.4528 | 0.4503 | -0.0329 | 0.0638 | 0.1394 | 0.0644 |

b is the weight the data put on the model when it disagrees with the Kalshi mid (0 = market right, 1 = model right).

Simulated P&L per contract net of taker fee, Binance-1s model, decision minutes 1..13:

| X | signals | optimistic | se opti | delay60s | se dela | pessimistic | se pess |
|---|---|---|---|---|---|---|---|
| 0.0300 | 53088.0000 | -0.0197 | 0.0052 | -0.0178 | 0.0048 | -0.1090 | 0.0051 |
| 0.0600 | 19508.0000 | -0.0246 | 0.0076 | -0.0218 | 0.0069 | -0.1233 | 0.0072 |
| 0.1000 | 5205.0000 | -0.0272 | 0.0126 | -0.0240 | 0.0113 | -0.1398 | 0.0119 |
| 0.1500 | 1176.0000 | -0.0658 | 0.0198 | -0.0537 | 0.0173 | -0.1955 | 0.0185 |

## Final-minute lock-in curve (Binance 1-second data; s = seconds since the 60-second averaging window opened)

| asset | s | n | sign of projected avg vs strike is right | share of windows with model p<1% or >99% | of those, share wrong | model logloss |
|---|---|---|---|---|---|---|
| BTC | 0 | 2939 | 0.9445 | 0.6353 | 0.0005 | 0.1273 |
| BTC | 10 | 2939 | 0.9609 | 0.6992 | 0.0005 | 0.1001 |
| BTC | 20 | 2939 | 0.9667 | 0.7540 | 0.0009 | 0.0847 |
| BTC | 30 | 2939 | 0.9731 | 0.7989 | 0.0004 | 0.0652 |
| BTC | 40 | 2939 | 0.9765 | 0.8200 | 0.0004 | 0.0574 |
| BTC | 50 | 2939 | 0.9792 | 0.8319 | 0.0004 | 0.0520 |
| BTC | 55 | 2939 | 0.9803 | 0.8343 | 0.0004 | 0.0521 |
| BTC | 58 | 2939 | 0.9796 | 0.8343 | 0.0004 | 0.0520 |
| ETH | 0 | 2939 | 0.9513 | 0.6288 | 0.0000 | 0.1198 |
| ETH | 10 | 2939 | 0.9639 | 0.6958 | 0.0005 | 0.0951 |
| ETH | 20 | 2939 | 0.9724 | 0.7649 | 0.0004 | 0.0743 |
| ETH | 30 | 2939 | 0.9782 | 0.8190 | 0.0004 | 0.0571 |
| ETH | 40 | 2939 | 0.9803 | 0.8571 | 0.0004 | 0.0458 |
| ETH | 50 | 2939 | 0.9823 | 0.8738 | 0.0000 | 0.0405 |
| ETH | 55 | 2939 | 0.9826 | 0.8744 | 0.0000 | 0.0410 |
| ETH | 58 | 2939 | 0.9826 | 0.8751 | 0.0000 | 0.0411 |

For comparison, the Kalshi quote at s=0 (candle close one minute before expiry), same period: mid <= 0.01 or >= 0.99 in 70.1% of windows, <= 0.03 or >= 0.97 in 77.6%; market-mid logloss at s=0 = 0.1097.
