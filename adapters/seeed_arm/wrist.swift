import AVFoundation
import CoreImage
import Foundation

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

final class Capture: NSObject, AVCaptureVideoDataOutputSampleBufferDelegate {
    let frame = DispatchSemaphore(value: 0)
    let context = CIContext()
    private(set) var jpeg: Data?

    func captureOutput(_ output: AVCaptureOutput, didOutput sample: CMSampleBuffer, from connection: AVCaptureConnection) {
        guard jpeg == nil, let pixelBuffer = sample.imageBuffer else { return }
        let image = CIImage(cvPixelBuffer: pixelBuffer)
        jpeg = context.jpegRepresentation(of: image, colorSpace: CGColorSpaceCreateDeviceRGB())
        if jpeg != nil { frame.signal() }
    }
}

guard CommandLine.arguments.count == 2 else { fail("Expected the wrist camera unique ID") }
let requestedID = CommandLine.arguments[1]
let devices = AVCaptureDevice.DiscoverySession(deviceTypes: [.external], mediaType: .video, position: .unspecified).devices
guard let device = devices.first(where: { $0.uniqueID.lowercased() == requestedID }) else {
    fail("The paired UVC wrist camera is unavailable")
}
if AVCaptureDevice.authorizationStatus(for: .video) == .notDetermined {
    let permission = DispatchSemaphore(value: 0)
    AVCaptureDevice.requestAccess(for: .video) { _ in permission.signal() }
    guard permission.wait(timeout: .now() + 8) == .success else { fail("Camera permission request expired") }
}
guard AVCaptureDevice.authorizationStatus(for: .video) == .authorized else {
    fail("Allow camera access for the host application in macOS Privacy & Security")
}

let session = AVCaptureSession()
let output = AVCaptureVideoDataOutput()
let listener = Capture()
let queue = DispatchQueue(label: "physicalos.wrist.capture")
do {
    let input = try AVCaptureDeviceInput(device: device)
    guard session.canAddInput(input) else { fail("Unable to attach the UVC wrist camera") }
    session.addInput(input)
} catch {
    fail("Unable to open the UVC wrist camera")
}
if session.canSetSessionPreset(.vga640x480) { session.sessionPreset = .vga640x480 }
guard session.canAddOutput(output) else { fail("Unable to enable wrist camera frame output") }
output.videoSettings = [kCVPixelBufferPixelFormatTypeKey as String: kCVPixelFormatType_32BGRA]
output.setSampleBufferDelegate(listener, queue: queue)
session.addOutput(output)
session.startRunning()
let captured = listener.frame.wait(timeout: .now() + 4)
session.stopRunning()
guard captured == .success, let jpeg = queue.sync(execute: { listener.jpeg }) else {
    fail("No JPEG received from the wrist camera")
}
FileHandle.standardOutput.write(jpeg)
