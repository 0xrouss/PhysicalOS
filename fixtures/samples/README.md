# Real capture samples

Real JPEGs from the demo cameras, with the result each one must give. `tests/test_samples.py` runs every entry, so a detection regression on real images fails CI.

## Add a sample

1. Take a capture with the camera in its demo position. Use the adapter's own capture command.
2. Save it as `fixtures/samples/<device_id>/<view>_<n>.jpg`. For example: `pinecone-01/front_1.jpg`.
3. Check it:

   ```bash
   PYTHONPATH=src uv run --python 3.12 --with opencv-contrib-python-headless \
     python -m physical_os.capture_check fixtures/samples/pinecone-01/front_1.jpg --view front --annotate data/annotated
   ```

4. Add it to `manifest.json`. The value is the view the image must satisfy, or `"none"` if it must show no fixture marker:

   ```json
   {"samples": {"pinecone-01/front_1.jpg": "front", "pinecone-02/empty_1.jpg": "none"}}
   ```

Keep each file under 200 KB. A 640×480 JPEG at quality 90 is about 30 to 60 KB.

## Variant label

If both cameras are Pinecones (README 3.3), the demo is a variant. It does not show swapping between cameras from two makers. The `device_id` folders make this visible.
