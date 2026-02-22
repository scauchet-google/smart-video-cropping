import asyncio
import sys

async def get_video_dimensions(source_url: str):
    if source_url.startswith("gs://"):
        source_url = source_url.replace("gs://", "https://storage.googleapis.com/")
    
    cmd = [
        "ffprobe", 
        "-v", "error", 
        "-select_streams", "v:0", 
        "-show_entries", "stream=width,height", 
        "-of", "csv=s=x:p=0", 
        source_url
    ]
    process = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await process.communicate()
    
    if process.returncode != 0:
        raise Exception(f"Failed to probe video dimensions: {stderr.decode()}")
        
    dimensions = stdout.decode().strip().split('x')
    return int(dimensions[0]), int(dimensions[1])

async def test():
    w, h = await get_video_dimensions("gs://cloud-samples-data/video/googlework_short.mp4")
    print(f"Width: {w}, Height: {h}")
    target_crop_width = int(h * (9/16))
    print(f"9:16 Crop Width: {target_crop_width}")
    
asyncio.run(test())
