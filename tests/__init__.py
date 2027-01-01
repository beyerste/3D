import os

# Tests sollen GitHub nicht abfragen
os.environ["UPDATE_CHECK"] = "0"
