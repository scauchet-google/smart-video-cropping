from google import genai
from google.genai import types
import logging

import json

logger = logging.getLogger(__name__)

class ModuleB_Brain:
    """
    Module B (The Brain): Intelligent Contextual Agent
    Uses Gemini 1.5 Pro via Vertex AI strictly.
    """
    def __init__(self, target_type="speaker"):
        # target_type: "speaker" or "action"
        self.target_type = target_type
        # Automatically connects to Vertex AI per .env variables
        self.client = genai.Client()

    async def analyze_scene(self, gcs_uri: str, tracking_data: list, shots_data: list) -> dict:
        """
        Calls Gemini with the video, the tracking data, and the shots data to select 
        the best track for each shot.
        Returns a dictionary mapping shot_id to selected track_id.
        """
        logger.info(f"Module B: Starting analysis for {gcs_uri} with target '{self.target_type}' via Vertex AI. Analyzing {len(shots_data)} shots.")
        
        # 1. Prepare the Prompt
        prompt = f"""
        You are an expert video director creating a 9:16 vertical crop from this 16:9 
        broadcast video. Your goal is to track the primary {self.target_type} for each shot.
        
        We have ran two algorithms on the scene:
        1. Shot Detector: Split the video into the following distinct "shots" (camera cuts):
        {shots_data}

        2. Algorithmic Tracker: Here are the available 'tracks' detected across the whole video 
        (each with an ID and confidence):
        {tracking_data}
        
        Based on the video content, for each shot, which track ID represents the correct subject to focus on?
        Answer ONLY with a valid JSON document mapping the `shot_id` (string) to the selected `track_id` (integer).
        Example: {{"shot_1": 1, "shot_2": 2}}
        If no suitable track is found for a shot, you may assign it `null` or the track ID that makes the most sense.
        Do not wrap the JSON in Markdown code blocks. Just return the raw JSON text.
        """

        # 2. Upload video for Gemini processing
        logger.info(f"Module B: Passing GCS URI directly to Vertex Gemini: {gcs_uri}")
        video_part = types.Part.from_uri(file_uri=gcs_uri, mime_type="video/mp4")
        
        try:
             # Run in synchronous mode, or if async is needed we can wrap in threadpool 
             # For genai beta, standard generate_content works well
             response = self.client.models.generate_content(
                model='gemini-3-flash-preview', 
                contents=[video_part, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                )
             )
             response_text = response.text
             
             # Attempt to parse the JSON
             selected_tracks_mapping = json.loads(response_text.strip())
             
             # Sometimes Gemini wraps the dictionary in a list
             if isinstance(selected_tracks_mapping, list) and len(selected_tracks_mapping) > 0:
                 selected_tracks_mapping = selected_tracks_mapping[0]
                 
             logger.info(f"Module B: Gemini selected tracks: {selected_tracks_mapping}")
             return selected_tracks_mapping
        except Exception as e:
             logger.error(f"Module B: Failed to parse Gemini output or call API. Error: {e}")
             logger.error(f"Module B: Raw text from Gemini: {getattr(response, 'text', 'No response text')}")
             
             # Fallback: assign track 1 to all shots
             fallback_track = tracking_data[0]['track_id'] if tracking_data else 1
             fallback_mapping = {shot["shot_id"]: fallback_track for shot in shots_data}
             logger.warning(f"Module B: Defaulting to fallback mapping: {fallback_mapping}")
             return fallback_mapping