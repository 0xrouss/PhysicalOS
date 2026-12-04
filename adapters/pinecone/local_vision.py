"""MaixPy inference in a persistent subprocess, outside the heartbeat loop."""

import argparse
import json
import logging
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import NamedTemporaryFile
from time import perf_counter

from capture import check_jpeg
from manifest import LOCAL_TOOLS

DETECT = "vision.detect.v1"
OCR = "vision.ocr.v1"
LOG = logging.getLogger("pinecone.vision")
MAX_REPLY = 65536


class VisionError(Exception):
    pass


class InvalidImage(VisionError):
    pass


class VisionWorker:
    def __init__(self):
        self.process = self.socket = self.reader = None

    def close(self):
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            self.reader.close()
            self.socket.close()
            self.process = self.socket = self.reader = None

    def start(self):
        host, child = socket.socketpair()
        try:
            with child:
                self.process = subprocess.Popen(
                    [sys.executable, str(Path(__file__).resolve()), "--worker-fd", str(child.fileno())],
                    pass_fds=(child.fileno(),))
        except BaseException:
            host.close()
            raise
        self.socket = host
        self.reader = host.makefile("rb")

    def infer(self, capability, jpeg, timeout):
        check_jpeg(jpeg)
        if self.process is None:
            self.start()
        with NamedTemporaryFile(prefix="pinecone-inference-", suffix=".jpg") as image_file:
            image_file.write(jpeg)
            image_file.flush()
            try:
                self.socket.settimeout(timeout)
                command = {"capability": capability, "path": image_file.name}
                self.socket.sendall(json.dumps(command).encode() + b"\n")
                reply = self.reader.readline(MAX_REPLY)
                if not reply.endswith(b"\n"):
                    raise ValueError("Inference process returned an incomplete response")
                result = json.loads(reply)
            except (OSError, ValueError) as exc:
                self.close()
                raise VisionError(type(exc).__name__) from exc
        if result.get("error") == "invalid_image":
            raise InvalidImage("MaixPy could not decode a supported JPEG")
        if "error" in result:
            raise VisionError(result["error"])
        if "model_load_ms" in result:
            LOG.info("loaded model=%s in %.1f ms", result["model"], result.pop("model_load_ms"))
        return result


def run_model(image, nn, models, request):
    capability = request["capability"]
    frame = image.load(request["path"])
    if frame is None or not (0 < frame.width() <= 1280 and 0 < frame.height() <= 960):
        return {"error": "invalid_image"}
    spec = LOCAL_TOOLS[capability]
    model_id = spec["properties"]["model"]
    result = {"model": model_id, "width": frame.width(), "height": frame.height()}
    if capability not in models:
        start = perf_counter()
        path = spec["model_path"]
        models[capability] = (nn.YOLOv5(model=path, dual_buff=False)
                              if capability == DETECT else nn.PP_OCR(path))
        result["model_load_ms"] = (perf_counter() - start) * 1000
    model = models[capability]
    if frame.format() != model.input_format():
        frame = frame.to_format(model.input_format())
    start = perf_counter()
    if capability == DETECT:
        detections = model.detect(frame, conf_th=0.35, iou_th=0.45)
        result["boxes"] = [
            {"label": model.labels[obj.class_id], "score": float(obj.score),
             "x": obj.x, "y": obj.y, "w": obj.w, "h": obj.h}
            for index, obj in enumerate(detections) if index < 100
        ]
        result["truncated"] = len(detections) > 100
    else:
        detections = model.detect(frame)
        lines = []
        truncated = len(detections) > 40
        for index, obj in enumerate(detections):
            if index == 40:
                break
            text = obj.char_str()
            truncated |= len(text) > 256
            points = obj.box.to_list()
            lines.append({
                "text": text[:256], "score": float(obj.score),
                "box": [[points[i], points[i + 1]] for i in range(0, 8, 2)],
            })
        result["lines"] = lines
        result["truncated"] = truncated
    result["inference_ms"] = round((perf_counter() - start) * 1000, 1)
    return result


def serve(fd):
    from maix import image, nn

    models = {}
    with socket.socket(fileno=fd) as channel, channel.makefile("rb") as reader:
        for line in reader:
            request = json.loads(line)
            try:
                reply = json.dumps(run_model(image, nn, models, request),
                                   ensure_ascii=False, allow_nan=False).encode()
            except Exception as exc:
                models.pop(request["capability"], None)
                reply = json.dumps({"error": type(exc).__name__}).encode()
            channel.sendall(reply + b"\n")


def main():
    parser = argparse.ArgumentParser(description="Run local detection or OCR on JPEGs on a PineaCam.")
    parser.add_argument("--worker-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("tool", choices=("detect", "ocr"), nargs="?")
    parser.add_argument("images", nargs="*", type=Path)
    args = parser.parse_args()
    if args.worker_fd is not None:
        serve(args.worker_fd)
        return
    if not args.tool or not args.images or not 0 < args.timeout <= 120:
        parser.error("Supply detect or ocr, at least one JPEG, and a timeout in (0, 120] seconds")
    capability = DETECT if args.tool == "detect" else OCR
    worker = VisionWorker()
    try:
        for path in args.images:
            print(json.dumps(worker.infer(capability, path.read_bytes(), args.timeout), ensure_ascii=False))
    except (OSError, ValueError, VisionError) as error:
        parser.exit(1, f"{error}\n")
    finally:
        worker.close()


if __name__ == "__main__":
    main()
