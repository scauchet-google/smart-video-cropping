import asyncio
import logging
import os
import uuid

logger = logging.getLogger(__name__)


class ModuleD_Hands:
    """
    Module D (The Hands): Video Rendering
    Uses local FFmpeg via Python subprocess for the Local Execution Architecture.
    """

    async def render_video(self, source_url: str, crop_expression: str, output_path: str, token: str = None):
        """
        Executes FFmpeg locally using the derived mathematical crop expression.
        """
        logger.info(f"Module D: Starting local FFmpeg render. Source: {source_url} -> Output: {output_path}")

        # Write the lengthy crop expression to a file to avoid command-line length limits
        filter_file = f"filter_{uuid.uuid4().hex}.txt"
        try:
            with open(filter_file, "w") as f:
                f.write(crop_expression)

            command = [
                "ffmpeg",
                "-y",  # Overwrite output if exists
            ]

            if token:
                command.extend(["-headers", f"Authorization: Bearer {token}"])

            command.extend(
                [
                    "-i",
                    source_url,
                    "-filter_script:v",
                    filter_file,
                    "-c:v",
                    "libx264",  # Ensure browser compatibility
                    "-pix_fmt",
                    "yuv420p",  # Essential for HTML5 <video> tag playback
                    "-c:a",
                    "copy",  # Copy audio stream without re-encoding
                    output_path,
                ]
            )

            logger.info(f"Module D: Executing command: {' '.join(command)}")

            # Run ffmpeg as a subprocess without blocking the asyncio loop
            process = await asyncio.create_subprocess_exec(
                *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
            )

            stdout, stderr = await process.communicate()

            if process.returncode != 0:
                logger.error(f"Module D: FFmpeg render failed. Stderr: {stderr.decode('utf-8')}")
                raise Exception("FFmpeg Rendering Failed")

            logger.info("Module D: Render completed successfully.")
            return output_path
        finally:
            if os.path.exists(filter_file):
                os.remove(filter_file)
