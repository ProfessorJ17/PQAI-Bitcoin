bind = "0.0.0.0:5000"
# Single worker is REQUIRED: create_app() takes an exclusive per-DB lock and
# runs the epoch scheduler + BTC/escrow scan loops in-process. Extra workers
# would either crash on the lock or (worse) run duplicate schedulers.
# threads>1 is safe — Flask handlers share the one Chain/DB via app.config.
workers = 1
threads = 4
timeout = 120
