import asyncio
from app.services.module_a_eyes import ModuleA_Eyes
from google.cloud import videointelligence

async def main():
    eyes = ModuleA_Eyes()
    # Let's hit the same public video
    gcs_uri = "gs://cloud-samples-data/video/googlework_short.mp4"
    print("Testing API...")
    
    # We will just print the raw response instead of parsing it normally
    features = [videointelligence.Feature.PERSON_DETECTION]
    request = videointelligence.AnnotateVideoRequest(input_uri=gcs_uri, features=features)
    
    loop = asyncio.get_event_loop()
    operation = await loop.run_in_executor(None, eyes.client.annotate_video, request)
    result = await loop.run_in_executor(None, operation.result, 600)
    
    annotation_result = result.annotation_results[0]
    
    print("Num person detections:", len(annotation_result.person_detection_annotations))
    for p in annotation_result.person_detection_annotations[:1]:  # Just first person
        for t in p.tracks[:1]:  # Just first track
            print("Track confidence:", t.confidence)
            print("Num timestamped objects:", len(t.timestamped_objects))
            if t.timestamped_objects:
                print("First timestamped object:")
                print(t.timestamped_objects[0])

if __name__ == "__main__":
    asyncio.run(main())
