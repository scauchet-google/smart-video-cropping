import asyncio

from app.services.module_a_eyes import ModuleA_Eyes


async def test():
    eyes = ModuleA_Eyes(target_type="speaker")
    print("Starting Module A Analysis...")
    try:
        tracking_data, shots_data = await eyes.analyze_video("gs://fsa-smart-crop-raw-input/sample.mp4")
        print(f"Tracking Data Tracks: {len(tracking_data)}")
        print(f"Shots: {len(shots_data)}")
    except Exception as e:
        print(f"Error in Module A: {e}")


if __name__ == "__main__":
    asyncio.run(test())
