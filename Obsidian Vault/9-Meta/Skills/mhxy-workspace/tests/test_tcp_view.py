"""tcp_view：纯标准库部分（PNG 编码、按 key 点叠加、帧号解析、dll 查找）。

真实解码依赖 tcp_core.dll，只在本机能找到 dll 且有样例 TCP 时跑（环境变量 MHXY_TEST_TCP 指向一个 .tcp）。
"""
from pathlib import Path
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import tcp_view as t


def read_png(path):
	data = Path(path).read_bytes()
	assert data[:8] == b"\x89PNG\r\n\x1a\n"
	pos, idat, w, h = 8, b"", None, None
	while pos < len(data):
		n, tag = struct.unpack(">I4s", data[pos:pos + 8])
		body = data[pos + 8:pos + 8 + n]
		crc = struct.unpack(">I", data[pos + 8 + n:pos + 12 + n])[0]
		assert crc == zlib.crc32(tag + body) & 0xFFFFFFFF
		if tag == b"IHDR":
			w, h = struct.unpack(">II", body[:8])
		elif tag == b"IDAT":
			idat += body
		pos += 12 + n
	raw = zlib.decompress(idat)
	rows = [raw[y * (w * 4 + 1) + 1:(y + 1) * (w * 4 + 1)] for y in range(h)]
	return w, h, rows


def solid(w, h, kx, ky, rgba):
	return t.Layer(w, h, kx, ky, bytearray(bytes(rgba) * (w * h)))


class PngTest(unittest.TestCase):
	def test_roundtrip(self):
		c = t.Canvas(3, 2, (1, 2, 3, 255))
		c.put(2, 1, (9, 8, 7, 6))
		with tempfile.TemporaryDirectory() as d:
			p = Path(d) / "a" / "x.png"
			c.save_png(p)
			w, h, rows = read_png(p)
		self.assertEqual((w, h), (3, 2))
		self.assertEqual(rows[0][:4], bytes((1, 2, 3, 255)))
		self.assertEqual(rows[1][8:12], bytes((9, 8, 7, 6)))

	def test_bgra_to_rgba(self):
		self.assertEqual(t.bgra_to_rgba(bytes((1, 2, 3, 4, 5, 6, 7, 8))), bytearray((3, 2, 1, 4, 7, 6, 5, 8)))


class StackTest(unittest.TestCase):
	def test_layers_align_on_key(self):
		low = solid(4, 4, 2, 3, (255, 0, 0, 255))
		top = solid(4, 4, 0, 0, (0, 255, 0, 255))
		c, kx, ky = t.stack_canvas([low, top], pad=5)
		px = lambda x, y: tuple(c.pixels[(y * c.w + x) * 4:(y * c.w + x) * 4 + 4])
		# 上层左上角落在 key 点，盖住下层；取点避开 key 点上画的红叉
		self.assertEqual(px(kx - 1, ky - 3), (255, 0, 0, 255))
		self.assertEqual(px(kx + 1, ky - 3), (255, 0, 0, 255))
		self.assertEqual(px(kx + 3, ky + 1), (0, 255, 0, 255))

	def test_alpha_zero_is_skipped(self):
		c = t.Canvas(2, 1, (10, 10, 10, 255))
		c.blit(solid(2, 1, 0, 0, (200, 200, 200, 0)), 0, 0)
		self.assertEqual(bytes(c.pixels), bytes((10, 10, 10, 255)) * 2)

	def test_hstack_width(self):
		s = t.hstack([t.Canvas(3, 2), t.Canvas(4, 5)])
		self.assertEqual((s.w, s.h), (3 + 4 + t.GAP, 5))


class ArgsTest(unittest.TestCase):
	def test_parse_frames(self):
		self.assertEqual(t.parse_frames(None, 11), [5])
		self.assertEqual(t.parse_frames("all", 3), [0, 1, 2])
		self.assertEqual(t.parse_frames("1,3-5", 9), [1, 3, 4, 5])

	def test_explicit_dll_must_exist(self):
		with self.assertRaises(t.TcpViewError):
			t.find_dll(str(Path(tempfile.gettempdir()) / "no_such_tcp_core.dll"))


@unittest.skipUnless(os.environ.get("MHXY_TEST_TCP"), "需要 MHXY_TEST_TCP 指向样例 TCP，且能找到 tcp_core.dll")
class DllTest(unittest.TestCase):
	def test_render_sample(self):
		core = t.TcpCore(t.find_dll())
		try:
			p = Path(os.environ["MHXY_TEST_TCP"])
			info = core.header(p)
			self.assertGreater(info["frames"], 0)
			with tempfile.TemporaryDirectory() as d:
				cells, notes = t.render_group(core, [p], "mid", 0, p.name)
				if cells:
					cells[0].save_png(Path(d) / "x.png")
					read_png(Path(d) / "x.png")
		finally:
			core.close()


if __name__ == "__main__":
	unittest.main()
