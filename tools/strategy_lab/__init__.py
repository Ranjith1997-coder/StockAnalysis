"""Research harness: parameterised option structures on captured chain data.

Not the paper-trading simulator: this screens strategy families (iron condor,
put spread, call spread) across strike distance, wing width, entry time, target
and stop. Fills use the touch price (sell bid, buy ask) with the same statutory
cost model as paper trading. One lot per trade.
"""
