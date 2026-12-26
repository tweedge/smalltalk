#!/usr/bin/env python3
"""Append a draft-only lm_head (`output.weight`) to the official DFlash2 GGUF.

The official LiquidAI LFM3-1.7B-DFlash2-Q4_0 drafter carries no
`output.weight`; llama.cpp then shares the target model's tied embedding /
output head for the draft pass. That Q5_K head is the single largest matmul of
the draft pass (128000 x 2048 x 8 rows: Q5_K 2.80 ms vs Q4_0 2.19 ms on Orin).
This tool splices a Q4_0 head taken from a target GGUF whose
`token_embd.weight` was requantized to Q4_0, so the drafter computes its own
logits with the cheaper Q4_0 head instead of borrowing the target's Q5_K head.

Pure stdlib (no numpy, no gguf-py). The draft file is copied verbatim - header,
KV metadata, tensor infos, tensor data - except that `tensor_count` grows by
one, one tensor info is appended, and the head tensor data is appended at the
aligned end of the data section. Keep the metadata byte-identical so the
derived file's SHA-256 is reproducible from the pinned inputs.

Usage:
    derive-draft-head.py <draft-in.gguf> <head-source.gguf> <draft-out.gguf>

<head-source.gguf> must contain a `token_embd.weight` tensor.
"""
import struct
import sys

GGUF_MAGIC = b"GGUF"

# scalar value types -> struct format
_SCALAR = {
    0: "<B",   # UINT8
    1: "<b",   # INT8
    2: "<H",   # UINT16
    3: "<h",   # INT16
    4: "<I",   # UINT32
    5: "<i",   # INT32
    6: "<f",   # FLOAT32
    7: "<?",   # BOOL
    10: "<Q",  # UINT64
    11: "<q",  # INT64
    12: "<d",  # FLOAT64
}
_TYPE_STRING = 8
_TYPE_ARRAY = 9
_TYPE_UINT64 = 10

# ggml_type -> (block values, block bytes) for the quant types a derived head
# source can carry. Enough for F32/F16 and the Q4_0/Q4_1/Q5_0/Q8_0/K-quant
# files llama-quantize can produce; unknown types are refused, not mis-sized.
_GGML_TYPES = {
    0: (1, 4),         # F32
    1: (1, 2),         # F16
    2: (32, 18),       # Q4_0
    3: (32, 20),       # Q4_1
    6: (32, 22),       # Q5_0
    8: (32, 34),       # Q8_0
    12: (256, 144),    # Q4_K
    13: (256, 176),    # Q5_K
    14: (256, 210),    # Q6_K
}


class Reader:
    def __init__(self, data):
        self.data = data
        self.pos = 0

    def read(self, n):
        if self.pos + n > len(self.data):
            raise ValueError("truncated GGUF")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def unpack(self, fmt):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def string(self):
        return self.read(self.unpack("<Q"))

    def value(self, vtype):
        if vtype in _SCALAR:
            return self.unpack(_SCALAR[vtype])
        if vtype == _TYPE_STRING:
            return self.string()
        if vtype == _TYPE_ARRAY:
            etype = self.unpack("<I")
            count = self.unpack("<Q")
            if etype in _SCALAR:
                return [self.unpack(_SCALAR[etype]) for _ in range(count)]
            if etype == _TYPE_STRING:
                return [self.string() for _ in range(count)]
            raise ValueError("unsupported nested array element type %d" % etype)
        raise ValueError("unsupported GGUF value type %d" % vtype)


def parse_gguf(data):
    r = Reader(data)
    if r.read(4) != GGUF_MAGIC:
        raise ValueError("not a GGUF file")
    version = r.unpack("<I")
    if version not in (2, 3):
        raise ValueError("unsupported GGUF version %d" % version)
    tensor_count = r.unpack("<Q")
    kv_count = r.unpack("<Q")
    kv_start = r.pos
    alignment = 32
    for _ in range(kv_count):
        key = r.string()
        vtype = r.unpack("<I")
        if key == b"general.alignment":
            if vtype != _TYPE_UINT64 and vtype != 4:
                raise ValueError("general.alignment is not an integer")
            alignment = r.value(vtype)
        else:
            r.value(vtype)
    kv_end = r.pos
    tensor_info_start = r.pos
    infos = []
    for _ in range(tensor_count):
        entry_start = r.pos
        name = r.string()
        n_dims = r.unpack("<I")
        dims = [r.unpack("<Q") for _ in range(n_dims)]
        gtype = r.unpack("<I")
        offset = r.unpack("<Q")
        infos.append({
            "name": name, "dims": dims, "type": gtype, "offset": offset,
            "raw": data[entry_start:r.pos],
        })
    tensor_info_end = r.pos
    data_offset = (tensor_info_end + alignment - 1) // alignment * alignment
    for info in infos:
        info["nbytes"] = tensor_nbytes(info)
    # the original data section may include trailing alignment padding
    data_bytes = max(info["offset"] + info["nbytes"] for info in infos)
    return {
        "version": version, "tensor_count": tensor_count, "kv_count": kv_count,
        "kv_start": kv_start, "kv_end": kv_end,
        "tensor_info_start": tensor_info_start, "tensor_info_end": tensor_info_end,
        "data_offset": data_offset, "data_bytes": data_bytes,
        "alignment": alignment, "infos": infos,
    }


def tensor_nbytes(info):
    if info["type"] not in _GGML_TYPES:
        raise ValueError("unsupported ggml type %d for %s" % (info["type"], info["name"].decode()))
    qk, tsize = _GGML_TYPES[info["type"]]
    n = 1
    for d in info["dims"]:
        n *= d
    if n % qk != 0:
        raise ValueError("tensor %s size %d not divisible by %d" % (info["name"].decode(), n, qk))
    return n // qk * tsize


def main():
    if len(sys.argv) != 4:
        print("usage: derive-draft-head.py <draft-in.gguf> <head-source.gguf> <draft-out.gguf>", file=sys.stderr)
        return 2
    draft_path, head_path, out_path = sys.argv[1:4]

    with open(draft_path, "rb") as f:
        draft = f.read()
    d = parse_gguf(draft)
    if any(i["name"] == b"output.weight" for i in d["infos"]):
        raise SystemExit("draft already has output.weight: %s" % draft_path)

    with open(head_path, "rb") as f:
        head = f.read()
    h = parse_gguf(head)
    src = [i for i in h["infos"] if i["name"] == b"token_embd.weight"]
    if len(src) != 1:
        raise SystemExit("head source must have exactly one token_embd.weight: %s" % head_path)
    src = src[0]
    src_start = h["data_offset"] + src["offset"]
    if src_start + src["nbytes"] > len(head):
        raise SystemExit("head source tensor data out of bounds")

    # tensor info of the appended output.weight, reusing the source dims/type
    new_name = b"output.weight"
    new_info = struct.pack("<Q", len(new_name)) + new_name
    new_info += struct.pack("<I", len(src["dims"]))
    new_info += b"".join(struct.pack("<Q", dim) for dim in src["dims"])
    new_info += struct.pack("<I", src["type"])
    # the new tensor goes at the aligned end of the existing tensor data
    new_offset = (d["data_bytes"] + d["alignment"] - 1) // d["alignment"] * d["alignment"]
    new_info += struct.pack("<Q", new_offset)

    out = bytearray()
    out += GGUF_MAGIC + struct.pack("<IQQ", d["version"], d["tensor_count"] + 1, d["kv_count"])
    out += draft[d["kv_start"]:d["kv_end"]]
    out += draft[d["tensor_info_start"]:d["tensor_info_end"]]
    out += new_info
    # the tensor info grew, so the data section shifts to the next alignment
    # boundary; copy the existing tensor bytes verbatim and pad the new tensor
    new_data_offset = (len(out) + d["alignment"] - 1) // d["alignment"] * d["alignment"]
    out += b"\x00" * (new_data_offset - len(out))
    out += draft[d["data_offset"]:d["data_offset"] + d["data_bytes"]]
    out += b"\x00" * (new_data_offset + new_offset - len(out))
    assert len(out) == new_data_offset + new_offset
    out += head[src_start:src_start + src["nbytes"]]
    # pad the file to the same alignment as llama.cpp/gguf-py writers
    pad = (-len(out)) % d["alignment"]
    out += b"\x00" * pad

    with open(out_path, "wb") as f:
        f.write(out)
    print("wrote %s (%d bytes): %s -> output.weight %s type=%d offset=%d" % (
        out_path, len(out), src["name"].decode(), src["dims"], src["type"], new_offset))
    return 0


if __name__ == "__main__":
    sys.exit(main())
