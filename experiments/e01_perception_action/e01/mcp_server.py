"""The skill layer as MCP tools (stdio), so any MCP agent host can be the cognition layer.

move, turn, stop and get_status keep the names, arguments and main result fields of the official Unitree navigation
server. Blocking tools run in worker threads: with plain `def` tools on this MCP SDK, `stop` would be queued until
the running `move` returns.
"""
import anyio
from mcp.server.fastmcp import FastMCP


def build(runtime):
    mcp = FastMCP("e01-simulated-robot", instructions="Simulated robot. No hardware. A latched safe stop can only be "
                  "cleared by the operator, not through these tools.")

    async def call(name, **parameters):
        return await anyio.to_thread.run_sync(lambda: runtime.call(name, parameters))

    @mcp.tool()
    async def move(direction: str, distance_m: float) -> dict:
        """Drive straight. direction: forward/backward; distance in metres, clamped to 5."""
        return await call("move", direction=direction, distance_m=distance_m)

    @mcp.tool()
    async def turn(angle_deg: float) -> dict:
        """Turn in place, positive is left, magnitude 10 to 360 degrees."""
        return await call("turn", angle_deg=angle_deg)

    @mcp.tool()
    async def reach_until_contact(max_travel_rad: float = 0.4, speed_rad_s: float = 0.1) -> dict:
        """Swing the right arm forward until the tactile layer reports contact."""
        return await call("reach_until_contact", max_travel_rad=max_travel_rad, speed_rad_s=speed_rad_s)

    @mcp.tool()
    async def retract() -> dict:
        """Return both arms to the default pose."""
        return await call("retract")

    @mcp.tool()
    async def stop() -> dict:
        """Cancel the running action and hold still. Works while another tool is running."""
        return runtime.stop("mcp_stop")

    @mcp.tool()
    async def get_status() -> dict:
        """Robot mode, active action and tactile state."""
        return runtime.status()

    return mcp
