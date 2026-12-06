# Catan Board Pace Generator (`catan.internal.therealrishabh.com`)

Runs the internal Catan board generator and personal game-duration logger from `/home/rishabh/Projects/catan`.

- **Internal URL**: `https://catan.internal.therealrishabh.com`
- **Service**: `catan.service` (loopback `127.0.0.1:8744`)
- **Project source**: `/home/rishabh/Projects/catan`
- **Runtime state**: `/srv/state/catan/catan.db` (SQLite database of generated boards and logged personal games)

## Operations

- View logs: `just logs catan.service`
- Restart after updating `/home/rishabh/Projects/catan`: `tools/admin systemctl restart catan.service`
- Run project tests: `projectctl exec catan -- pytest -v`
