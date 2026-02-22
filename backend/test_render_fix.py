import asyncio
import subprocess

from app.services.module_c_touch import generate_ffmpeg_expression
from app.services.module_d_hands import ModuleD_Hands


async def test():
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=1280x720:d=2",
            "-c:v",
            "libx264",
            "dummy.mp4",
        ],
        check=True,
    )

    trajectories = []
    for i in range(500):
        t = i * 0.05
        trajectories.append({"t": t, "v_x": 640 + i})

    expr = generate_ffmpeg_expression(trajectories, 320, 1280)

    hands = ModuleD_Hands()
    try:
        await hands.render_video("dummy.mp4", expr, "out_final.mp4")
        print("Render Success!")
    except Exception as e:
        print(f"Render Failed: {e}")


if __name__ == "__main__":
    asyncio.run(test())
