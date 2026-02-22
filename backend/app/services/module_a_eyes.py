from google.cloud import videointelligence
import logging
import asyncio

logger = logging.getLogger(__name__)

class ModuleA_Eyes:
    """
    Module A (The Eyes): Temporal Segmentation & Geometric Indexing
    Uses GCP Video Intelligence API to track people or objects.
    """
    def __init__(self, target_type="speaker"):
        # target_type: "speaker" (Person Detection) or "action" (Object Tracking)
        self.target_type = target_type
        self.client = videointelligence.VideoIntelligenceServiceClient()

    async def analyze_video(self, gcs_uri: str) -> dict:
        """
        Calls the Video Intelligence API asynchronously.
        Returns the raw parsed tracking data.
        """
        logger.info(f"Module A: Starting analysis for {gcs_uri} with target '{self.target_type}'")
        
        # We use PERSON_DETECTION for speakers, and optionally OBJECT_TRACKING for action
        # We also request SHOT_CHANGE_DETECTION to partition the video into shots
        features = [
            videointelligence.Feature.PERSON_DETECTION,
            videointelligence.Feature.SHOT_CHANGE_DETECTION
        ]
        
        person_config = videointelligence.PersonDetectionConfig(
            include_bounding_boxes=True
        )
        video_context = videointelligence.VideoContext(
            person_detection_config=person_config
        )

        request = videointelligence.AnnotateVideoRequest(
            input_uri=gcs_uri,
            features=features,
            video_context=video_context,
        )

        logger.info("Module A: Dispatching request to GCP Video Intelligence API...")
        
        # We run the synchronous GCP call in a threadpool to avoid blocking FastAPI
        loop = asyncio.get_event_loop()
        operation = await loop.run_in_executor(None, self.client.annotate_video, request)
        
        logger.info("Module A: Waiting for GCP operation to complete...")
        # Note: In a real production system, you'd want to poll this or use webhooks for very long videos.
        # For local execution testing, waiting for the result is fine.
        result = await loop.run_in_executor(None, operation.result, 600)

        logger.info("Module A: Analysis complete.")
        annotation_result = result.annotation_results[0]
        
        if getattr(annotation_result.error, "message", None):
            raise Exception(f"Video Intelligence API Error: {annotation_result.error.message}")
            
        tracking_data = self._parse_person_annotations(annotation_result)
        shots_data = self._parse_shot_annotations(annotation_result)
        
        return tracking_data, shots_data

    def _parse_person_annotations(self, annotation_result) -> list:
        """
        Extracts tracks and bounding boxes from the GCP response.
        """
        tracks = []
        for person_annotation in annotation_result.person_detection_annotations:
            for track_info in person_annotation.tracks:
                track_id = len(tracks) + 1
                confidence = track_info.confidence
                
                frames = []
                for timestamped_object in track_info.timestamped_objects:
                    # Time offset in seconds
                    time_offset = timestamped_object.time_offset.seconds + (timestamped_object.time_offset.microseconds / 1e6)
                    
                    # Bounding Box
                    box = timestamped_object.normalized_bounding_box
                    frames.append({
                        "time_offset": time_offset,
                        "x_min": box.left,
                        "y_min": box.top,
                        "x_max": box.right,
                        "y_max": box.bottom
                    })
                
                tracks.append({
                    "track_id": track_id,
                    "confidence": confidence,
                    "frames": frames
                })
        
        return tracks

    def _parse_shot_annotations(self, annotation_result) -> list:
        """
        Extracts shot boundaries from the GCP response.
        """
        shots = []
        for i, shot in enumerate(annotation_result.shot_annotations):
            start_time = shot.start_time_offset.seconds + (shot.start_time_offset.microseconds / 1e6)
            end_time = shot.end_time_offset.seconds + (shot.end_time_offset.microseconds / 1e6)
            
            shots.append({
                "shot_id": f"shot_{i + 1}",
                "start_time": start_time,
                "end_time": end_time
            })
            
        return shots