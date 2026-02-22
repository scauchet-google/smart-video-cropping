import asyncio
import os
import sys
from dotenv import load_dotenv

# Add backend directory to path so we can import app modules
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services.module_d_hands import ModuleD_Hands
from app.services.module_c_touch import generate_ffmpeg_expression
from app.main import get_video_dimensions

load_dotenv()

async def simulate_render():
    print("🎬 Starting Local FFmpeg Simulation...")
    source_url = "https://storage.googleapis.com/cloud-samples-data/video/googlework_short.mp4"
    
    # 1. Probe for dimensions
    print(f"📏 Probing dimensions for: {source_url}")
    try:
        width, height = await get_video_dimensions(source_url)
        print(f"✅ Detected Dimensions: {width}x{height}")
    except Exception as e:
        print(f"❌ Failed to probe dimensions: {e}")
        return

    # 2. Simulate Touch Output (Module C)
    crop_width = int(height * (9/16))
    print(f"📐 Calculated 9:16 Crop Width: {crop_width}")
    
    # Fake a trajectory for a subject walking across the center
    trajectories = [
        {"t": 0.0, "v_x": width / 2},
        {"t": 10.0, "v_x": width / 2 + 50},
        {"t": 20.0, "v_x": width / 2 - 50},
        {"t": 35.0, "v_x": width / 2}
    ]
    
    crop_expr = generate_ffmpeg_expression(trajectories, crop_width, width)
    print(f"🧮 Generated Crop Expression: {crop_expr}")
    
    # 3. Render (Module D)
    hands = ModuleD_Hands()
    output_path = "./test_simulation_output.mp4"
    
    print("⏳ Running FFmpeg... This might take a few seconds.")
    try:
        result_path = await hands.render_video(source_url, crop_expr, output_path)
        print(f"🎉 Success! Simulated render saved to {result_path}")
    except Exception as e:
        print(f"❌ FFmpeg Render Failed: {e}")
        
if __name__ == "__main__":
    asyncio.run(simulate_render())
