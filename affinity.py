"""Drives Affinity through its local MCP server: builds the paint buffer document and exports the paint.

Affinity's scripts can only reach files on the Desktop, so the buffer folder must live there.
This module must not import bpy, so it can be tested outside Blender.
"""

import http.client
import json
import queue
import threading
from urllib.parse import urljoin, urlparse

HOST = "localhost"
PORT = 6767
CONNECT_TIMEOUT = 5
SCRIPT_TIMEOUT = 120

PAINT_GROUP = "Paint"
REFERENCE_SUFFIX = " (reference)"
DOCUMENT_NAME = "paint-buffer.af"
PAINT_EXPORT_NAME = "paint.png"

_RESULT_PREFIX = "RESULT "


class AffinityError(Exception):
    """Affinity could not be reached, or a script failed."""


class _Client:
    """One MCP session over the HTTP+SSE transport."""

    def __init__(self):
        self._messages: queue.Queue = queue.Queue()
        self._endpoint = ""
        self._ready = threading.Event()
        self._next_id = 0
        try:
            self._stream = http.client.HTTPConnection(
                HOST, PORT, timeout=CONNECT_TIMEOUT
            )
            self._stream.request("GET", "/sse", headers={"Accept": "text/event-stream"})
            response = self._stream.getresponse()
        except OSError as error:
            raise AffinityError(
                "Can't reach Affinity. Start it and enable the MCP server in its settings."
            ) from error
        if self._stream.sock is not None:
            self._stream.sock.settimeout(None)
        threading.Thread(target=self._listen, args=(response,), daemon=True).start()
        if not self._ready.wait(CONNECT_TIMEOUT):
            raise AffinityError("Affinity's MCP server did not answer")
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "ninos-tools", "version": "1"},
            },
        )
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})
        # Affinity refuses to run scripts in a session that hasn't read this
        self.call_tool("read_sdk_documentation_topic", {"filename": "preamble"})

    def close(self):
        self._stream.close()

    def _listen(self, response):
        event, data = "", []
        try:
            for raw in response:
                line = raw.decode().rstrip("\r\n")
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data.append(line[5:].lstrip())
                elif not line:
                    payload = "\n".join(data)
                    if event == "endpoint":
                        target = urlparse(urljoin("/sse", payload))
                        self._endpoint = target.path + (
                            "?" + target.query if target.query else ""
                        )
                        self._ready.set()
                    elif payload:
                        self._messages.put(json.loads(payload))
                    event, data = "", []
        except (OSError, ValueError, AttributeError):
            # the stream was closed from under us; nothing left to read
            pass

    def _post(self, body):
        connection = http.client.HTTPConnection(HOST, PORT, timeout=CONNECT_TIMEOUT)
        try:
            connection.request(
                "POST",
                self._endpoint,
                json.dumps(body),
                {"Content-Type": "application/json"},
            )
            connection.getresponse().read()
        finally:
            connection.close()

    def request(self, method, params, timeout=CONNECT_TIMEOUT):
        self._next_id += 1
        request_id = self._next_id
        self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )
        while True:
            try:
                message = self._messages.get(timeout=timeout)
            except queue.Empty:
                raise AffinityError("Affinity took too long to answer") from None
            if message.get("id") == request_id:
                if "error" in message:
                    raise AffinityError(str(message["error"].get("message", message)))
                return message.get("result", {})

    def call_tool(self, name, arguments, timeout=CONNECT_TIMEOUT):
        result = self.request(
            "tools/call", {"name": name, "arguments": arguments}, timeout
        )
        text = "\n".join(
            item.get("text", "") for item in result.get("content", []) if item
        )
        if result.get("isError"):
            raise AffinityError(text or "Affinity reported an error")
        return text


def _run_script(body, params):
    """Run a script in Affinity and return the object it reports."""
    script = _SCRIPT_HEADER.replace("__PARAMS__", json.dumps(params)) + body
    client = _Client()
    try:
        output = client.call_tool("execute_script", {"script": script}, SCRIPT_TIMEOUT)
    finally:
        client.close()
    for line in reversed(output.splitlines()):
        if line.startswith(_RESULT_PREFIX):
            result = json.loads(line[len(_RESULT_PREFIX) :])
            if "error" in result:
                message = result["error"]
                if "PERMISSION_DENIED" in message or "NOT_ALLOWED" in message:
                    message = (
                        "Affinity refused file access. Enable file system access in its "
                        "MCP settings, and keep the buffer folder on the Desktop."
                    )
                raise AffinityError(message)
            return result
    raise AffinityError(f"Unexpected answer from Affinity: {output[-300:]}")


def send_layers(folder, width, height, layers):
    """Rebuild the paint buffer document.

    `layers` lists the reference layers bottom to top as (name, file name, above_paint).
    """
    return _run_script(
        _SEND_SCRIPT,
        {
            "folder": folder,
            "width": width,
            "height": height,
            "layers": [
                {"name": name + REFERENCE_SUFFIX, "file": file, "above": above}
                for name, file, above in layers
            ],
        },
    )


def export_paint(folder):
    """Export the Paint group alone to the buffer folder. Returns the PNG path, or None if it is empty."""
    result = _run_script(_EXPORT_SCRIPT, {"folder": folder})
    return result.get("path")


_SCRIPT_HEADER = """
const P = __PARAMS__;
const PAINT = %s;
const DOC_PATH = P.folder + '/' + %s;
const { Document, NewDocumentOptions, FileExportOptions, FileExportArea } = require('/document.js');
const { RasterNodeDefinition, ContainerNodeDefinition } = require('/nodes.js');
const { Bitmap, PixelBuffer, RasterFormat } = require('/rasterobject.js');
const { Selection } = require('/selections.js');
const { UnitType } = require('/units.js');

function report(result) { console.log('RESULT ' + JSON.stringify(result)); }
function openDocument() {
    for (const doc of Document.all) if (doc.path === DOC_PATH) return doc;
    return null;
}
function topLevel(doc) { return [...doc.rootNode.firstChild.children]; }
function paintGroup(doc) {
    return topLevel(doc).find(n => n.isContainerNode && n.userDescription === PAINT) ?? null;
}
""" % (json.dumps(PAINT_GROUP), json.dumps(DOCUMENT_NAME))

_SEND_SCRIPT = """
function createDocument() {
    const options = NewDocumentOptions.createDefault();
    options.units = UnitType.Pixel;
    options.dpi = 72;
    options.width = P.width;
    options.height = P.height;
    options.isTransparentBackground = true;
    options.createArtboard = false;
    options.rasterFormat = RasterFormat.RGBA8;
    const doc = Document.create(options);
    doc.saveAs(DOC_PATH);
    return doc;
}
function addLayer(doc, name, bitmap, parent) {
    const definition = RasterNodeDefinition.create(RasterFormat.RGBA8);
    definition.userDescription = name;
    definition.bitmap = bitmap;
    doc.addNode(definition, parent);
}
function emptyBitmap() {
    // New buffers are not guaranteed to be cleared
    const buffer = PixelBuffer.create(P.width, P.height, RasterFormat.RGBA8);
    new Uint8Array(buffer.buffer).fill(0);
    return buffer.createCompatibleBitmap(true);
}
function addReference(doc, layer) {
    addLayer(doc, layer.name, Bitmap.loadFromFile(P.folder + '/' + layer.file), doc.rootNode.firstChild);
    topLevel(doc).find(n => n.userDescription === layer.name).lock();
}
try {
    let doc = openDocument();
    let reused = doc !== null;
    if (doc && (Math.round(doc.widthPixels) !== P.width || Math.round(doc.heightPixels) !== P.height)) {
        doc.close();
        doc = null;
        reused = false;
    }
    if (!doc) doc = createDocument();
    for (const node of topLevel(doc)) {
        if (node.isLocked) node.unlock();
        node.delete();
    }
    for (const layer of P.layers) if (!layer.above) addReference(doc, layer);
    doc.addNode(ContainerNodeDefinition.create(PAINT), doc.rootNode.firstChild);
    const group = paintGroup(doc);
    addLayer(doc, 'Paint 1', emptyBitmap(), group);
    for (const layer of P.layers) if (layer.above) addReference(doc, layer);
    doc.selection = Selection.create(doc, group.firstChild);
    report({ reused: reused });
} catch (error) {
    report({ error: String(error) });
}
"""

_EXPORT_SCRIPT = """
try {
    const doc = openDocument();
    if (!doc) throw new Error('The paint buffer document is not open in Affinity');
    const group = paintGroup(doc);
    if (!group) throw new Error('The paint buffer document has no "' + PAINT + '" group');
    if (!group.firstChild) {
        report({ path: null });
    } else {
        const path = P.folder + '/' + %s;
        const others = topLevel(doc).filter(n => !n.isSameNode(group) && n.isVisible);
        // Exporting the group by selection crops to the painted area, so export the
        // whole document with everything else hidden, then undo the hiding.
        if (others.length) doc.hideSelection(Selection.create(doc, others));
        try {
            doc.export(path, FileExportOptions.createWithPresetName('PNG'), FileExportArea.createForWholeDocument());
        } finally {
            if (others.length) doc.history.undo();
        }
        report({ path: path });
    }
} catch (error) {
    report({ error: String(error) });
}
""" % json.dumps(PAINT_EXPORT_NAME)
