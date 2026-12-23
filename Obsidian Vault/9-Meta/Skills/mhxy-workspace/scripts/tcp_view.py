# -*- coding: utf-8 -*-
"""TCP 预览：读 TCP 头和每帧 key 点，把帧渲染成 PNG 并标出 key 点，多层按 key 点叠加。

解码依赖引擎工具库 tcp_core.dll（x64，同目录的依赖库一并需要），只读不改资源。
脚本本身只用标准库：PNG 编码、图层叠加、key 点标记都在这里实现。

用法见 references/tcp-view.md。
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import struct
import sys
import tempfile
import time
import zlib
from pathlib import Path

DLL_ENV = "MHXY_TCP_CORE_DLL"
DLL_CANDIDATES = (
	r"P:\pencil_res\client_tool\resconverter\tcp_core.dll",
	r"H:\engine_xyq\trunk\mhxy_tools_bin\Visual_Studio_17_2022\RelWithDebInfo\tcp_core.dll",
)
BG = (55, 55, 65, 255)
KEY_COLOR = (255, 40, 40, 255)
GAP = 10


class TcpViewError(Exception):
	pass


# ---------------------------------------------------------------- dll

def find_dll(explicit: str | None = None) -> Path:
	if explicit:
		if Path(explicit).is_file():
			return Path(explicit)
		raise TcpViewError("--dll 指定的文件不存在：%s" % explicit)
	tried = []
	for cand in (explicit, os.environ.get(DLL_ENV), *DLL_CANDIDATES):
		if not cand:
			continue
		tried.append(cand)
		p = Path(cand)
		if p.is_file():
			return p
	raise TcpViewError(
		"找不到 tcp_core.dll，已查：%s。用 --dll 或环境变量 %s 指定；"
		"通常在 P:\\pencil_res\\client_tool\\resconverter\\（需要挂上 P 盘）。" % ("；".join(tried) or "无", DLL_ENV)
	)


class TcpCore:
	def __init__(self, dll: Path):
		self.dll = dll
		if hasattr(os, "add_dll_directory"):
			os.add_dll_directory(str(dll.parent))
		try:
			lib = ctypes.CDLL(str(dll))
		except OSError as exc:
			raise TcpViewError("tcp_core.dll 加载失败（需要 64 位 Python，且同目录依赖库齐全）：%s" % exc) from exc
		lib.GetTcpInfo.argtypes = [ctypes.c_char_p] + [ctypes.POINTER(ctypes.c_int)] * 8
		lib.GetTcpInfo.restype = ctypes.c_void_p
		lib.DestroyTcpInfo.argtypes = [ctypes.c_void_p]
		lib.Tcp2Buffer.argtypes = (
			[ctypes.c_void_p, ctypes.c_bool, ctypes.c_int, ctypes.c_int]
			+ [ctypes.POINTER(ctypes.c_int)] * 6
			+ [ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int]
		)
		lib.Tcp2Buffer.restype = ctypes.c_int
		self.lib = lib
		self._tmp = Path(tempfile.mkdtemp(prefix="tcp_view_"))
		self._copies: dict[str, Path] = {}

	def close(self):
		shutil.rmtree(self._tmp, ignore_errors=True)

	def _ascii_path(self, path: Path) -> bytes:
		# dll 按 GBK 解析路径，中文目录/文件名不可靠：统一复制到纯 ASCII 临时名
		key = str(path.resolve())
		if key not in self._copies:
			if not path.is_file():
				raise TcpViewError("文件不存在：%s" % path)
			dst = self._tmp / ("f%d.tcp" % len(self._copies))
			shutil.copyfile(path, dst)
			self._copies[key] = dst
		return str(self._copies[key]).encode("ascii")

	def _open(self, path: Path):
		vals = [ctypes.c_int() for _ in range(8)]
		ctx = self.lib.GetTcpInfo(self._ascii_path(path), *[ctypes.byref(v) for v in vals])
		if not ctx:
			raise TcpViewError("GetTcpInfo 解析失败（不是 TCP，或格式不支持）：%s" % path)
		w, h, kx, ky, ver, frames, dirs, pal = [v.value for v in vals]
		info = {"width": w, "height": h, "kx": kx, "ky": ky, "version": ver,
				"frames": frames, "directions": dirs, "palcount": pal}
		return ctx, info

	def header(self, path: Path) -> dict:
		ctx, info = self._open(path)
		self.lib.DestroyTcpInfo(ctx)
		return info

	def info(self, path: Path) -> dict:
		ctx, info = self._open(path)
		try:
			info["frame_keys"] = [
				[self._frame(ctx, info, f, d, want_pixels=False)[1:5] for f in range(info["frames"])]
				for d in range(info["directions"])
			]
		finally:
			self.lib.DestroyTcpInfo(ctx)
		return info

	def _frame(self, ctx, info, frame, direction, want_pixels=True):
		kx, ky, w, h, pw, ph = [ctypes.c_int() for _ in range(6)]
		size = max(info["width"] * info["height"] * 4, 16 * 1024 * 1024)
		buf = (ctypes.c_ubyte * size)()
		r = self.lib.Tcp2Buffer(ctx, True, int(frame), int(direction),
								*[ctypes.byref(x) for x in (kx, ky, w, h, pw, ph)], buf, size)
		if r not in (0, 1):
			raise TcpViewError("Tcp2Buffer 失败（返回 %s），帧 %s 方向 %s" % (r, frame, direction))
		W, H = w.value, h.value
		pixels = None
		if want_pixels and W > 0 and H > 0:
			pixels = bgra_to_rgba(bytes(buf[:W * H * 4]))
		return pixels, W, H, kx.value, ky.value

	def frame(self, path: Path, frame: int, direction: int = 0):
		"""返回 Layer；空帧返回 None。帧号超出范围报错。"""
		ctx, info = self._open(path)
		try:
			if not 0 <= frame < info["frames"]:
				raise TcpViewError("%s 只有 %d 帧（0..%d），没有第 %d 帧" % (path.name, info["frames"], info["frames"] - 1, frame))
			if not 0 <= direction < info["directions"]:
				raise TcpViewError("%s 只有 %d 个方向，没有方向 %d" % (path.name, info["directions"], direction))
			pixels, w, h, kx, ky = self._frame(ctx, info, frame, direction)
		finally:
			self.lib.DestroyTcpInfo(ctx)
		if pixels is None:
			return None
		return Layer(w, h, kx, ky, pixels)


# ---------------------------------------------------------------- 图像（纯标准库）

def bgra_to_rgba(raw: bytes) -> bytearray:
	out = bytearray(raw)
	out[0::4], out[2::4] = raw[2::4], raw[0::4]
	return out


class Layer:
	def __init__(self, w, h, kx, ky, pixels):
		self.w, self.h, self.kx, self.ky, self.pixels = w, h, kx, ky, pixels


class Canvas:
	def __init__(self, w: int, h: int, color=BG):
		self.w, self.h = w, h
		self.pixels = bytearray(bytes(color) * (w * h))

	def blit(self, layer: Layer, x0: int, y0: int):
		"""把 layer 以普通（非预乘）alpha 叠到 (x0, y0)，超出画布的部分裁掉。"""
		src, dst, W = layer.pixels, self.pixels, self.w
		for y in range(layer.h):
			cy = y0 + y
			if not 0 <= cy < self.h:
				continue
			for x in range(layer.w):
				cx = x0 + x
				if not 0 <= cx < W:
					continue
				s = (y * layer.w + x) * 4
				a = src[s + 3]
				if a == 0:
					continue
				d = (cy * W + cx) * 4
				if a == 255:
					dst[d:d + 4] = src[s:s + 4]
					continue
				da = dst[d + 3]
				oa = a + da * (255 - a) // 255
				for c in range(3):
					dst[d + c] = (src[s + c] * a + dst[d + c] * da * (255 - a) // 255) // max(oa, 1)
				dst[d + 3] = oa

	def put(self, x, y, color):
		if 0 <= x < self.w and 0 <= y < self.h:
			d = (y * self.w + x) * 4
			self.pixels[d:d + 4] = bytes(color)

	def cross(self, x, y, r=8, color=KEY_COLOR):
		for i in range(-r, r + 1):
			for t in (-1, 0, 1):
				self.put(x + i, y + i + t, color)
				self.put(x + i, y - i + t, color)

	def paste(self, other: "Canvas", x0: int, y0: int):
		for y in range(other.h):
			cy = y0 + y
			if 0 <= cy < self.h:
				d = (cy * self.w + x0) * 4
				n = min(other.w, self.w - x0) * 4
				self.pixels[d:d + n] = other.pixels[y * other.w * 4:y * other.w * 4 + n]

	def save_png(self, path: Path):
		raw = bytearray()
		row = self.w * 4
		for y in range(self.h):
			raw.append(0)
			raw += self.pixels[y * row:(y + 1) * row]

		def chunk(tag, data):
			c = struct.pack(">I", len(data)) + tag + data
			return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

		png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", self.w, self.h, 8, 6, 0, 0, 0))
		png += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
		path.parent.mkdir(parents=True, exist_ok=True)
		path.write_bytes(png)


def stack_canvas(layers: list[Layer], pad: int = 20) -> tuple[Canvas, int, int]:
	"""按 key 点对齐叠加（列表顺序 = 从下到上），返回画布和 key 点在画布上的坐标。"""
	left = max([l.kx for l in layers] + [pad])
	top = max([l.ky for l in layers] + [pad])
	right = max([l.w - l.kx for l in layers] + [pad])
	bottom = max([l.h - l.ky for l in layers] + [pad])
	c = Canvas(left + right + 2 * pad, top + bottom + 2 * pad)
	kx, ky = left + pad, top + pad
	for l in layers:
		c.blit(l, kx - l.kx, ky - l.ky)
	c.cross(kx, ky)
	return c, kx, ky


def hstack(canvases: list[Canvas]) -> Canvas:
	w = sum(c.w for c in canvases) + GAP * (len(canvases) - 1)
	h = max(c.h for c in canvases)
	sheet = Canvas(w, h, (30, 30, 30, 255))
	x = 0
	for c in canvases:
		sheet.paste(c, x, 0)
		x += c.w + GAP
	return sheet


# ---------------------------------------------------------------- 命令

def parse_frames(spec: str | None, total: int) -> list[int]:
	if spec in (None, "", "mid"):
		return [total // 2]
	if spec == "all":
		return list(range(total))
	out = []
	for part in spec.split(","):
		part = part.strip()
		if "-" in part:
			a, b = part.split("-", 1)
			out.extend(range(int(a), int(b) + 1))
		elif part:
			out.append(int(part))
	return out


def default_out(root: str) -> Path:
	return Path(root) / ".mhxy-workspace" / "reports" / "tcp_view" / time.strftime("%Y%m%d-%H%M%S")


def safe_stem(path: Path) -> str:
	return "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in path.stem)


def render_group(core: TcpCore, paths: list[Path], frames_spec, direction, label):
	"""一组图层（从下到上）在若干帧上叠加，返回 (画布列表, 说明列表)。"""
	counts = {p: core.header(p)["frames"] for p in paths}
	total = max(counts.values())
	cells, notes = [], []
	for f in parse_frames(frames_spec, total):
		if not 0 <= f < total:
			raise TcpViewError("%s 最多 %d 帧（0..%d），没有第 %d 帧" % (label, total, total - 1, f))
		layers = []
		for p in paths:
			if f >= counts[p]:
				continue
			l = core.frame(p, f, direction)
			if l is not None:
				layers.append(l)
		if not layers:
			notes.append({"label": label, "frame": f, "empty": True})
			continue
		c, kx, ky = stack_canvas(layers)
		cells.append(c)
		notes.append({"label": label, "frame": f, "size": [c.w, c.h], "key_on_canvas": [kx, ky],
					  "layers": [{"w": l.w, "h": l.h, "kx": l.kx, "ky": l.ky} for l in layers]})
	return cells, notes


def cmd_info(core, args):
	return {str(p): core.info(Path(p)) for p in args.tcp}


def cmd_render(core, args):
	out = Path(args.out) if args.out else default_out(args.root)
	files = []
	for p in map(Path, args.tcp):
		cells, notes = render_group(core, [p], args.frames, args.dir, p.name)
		for c, n in zip(cells, [n for n in notes if not n.get("empty")]):
			f = out / ("%s_d%d_f%02d.png" % (safe_stem(p), args.dir, n["frame"]))
			c.save_png(f)
			files.append({"png": str(f), **n})
		files += [n for n in notes if n.get("empty")]
	return {"out": str(out), "files": files}


def cmd_stack(core, args):
	out = Path(args.out) if args.out else default_out(args.root)
	paths = [Path(p) for p in args.tcp]
	cells, notes = render_group(core, paths, args.frames, args.dir, " + ".join(p.name for p in paths))
	if not cells:
		raise TcpViewError("所选帧全是空帧")
	f = out / ("stack_%s.png" % safe_stem(paths[-1]))
	hstack(cells).save_png(f)
	return {"png": str(f), "order": "从左到右依次为各帧；每格内从下到上叠加：" + " -> ".join(p.name for p in paths), "cells": notes}


def cmd_sheet(core, args):
	out = Path(args.out) if args.out else default_out(args.root)
	cells, notes = [], []
	for item in args.tcp:
		paths = [Path(p) for p in item.split("+")]
		c, n = render_group(core, paths, args.frames, args.dir, " + ".join(p.name for p in paths))
		cells += c
		notes += [x for x in n if not x.get("empty")]
	if not cells:
		raise TcpViewError("所选帧全是空帧")
	f = out / "sheet.png"
	hstack(cells).save_png(f)
	return {"png": str(f), "cells_left_to_right": notes}


def build_parser():
	ap = argparse.ArgumentParser(description="TCP 预览（只读）：帧渲染、key 点标记、多层按 key 点叠加")
	ap.add_argument("--dll", help="tcp_core.dll 路径；也可用环境变量 %s" % DLL_ENV)
	sub = ap.add_subparsers(dest="cmd", required=True)

	def common(p, frames=True):
		p.add_argument("--root", default=".", help="工作区根目录，默认输出到 <root>/.mhxy-workspace/reports/tcp_view/<时间>/")
		p.add_argument("--out", help="输出目录")
		p.add_argument("--dir", type=int, default=0, help="方向号，默认 0")
		if frames:
			p.add_argument("--frames", default="mid", help="帧号：mid（默认，中间帧）、all、或 2,5 / 3-6")

	p = sub.add_parser("info", help="打印 TCP 头和每帧 key 点")
	p.add_argument("tcp", nargs="+")
	p = sub.add_parser("render", help="每个 TCP 的指定帧单独出 PNG，红叉为 key 点")
	p.add_argument("tcp", nargs="+")
	common(p)
	p = sub.add_parser("stack", help="多个 TCP 按 key 点叠加（参数顺序 = 从下到上）")
	p.add_argument("tcp", nargs="+")
	common(p)
	p = sub.add_parser("sheet", help="多组拼成一张横向对比图；一组内用 + 连接表示叠加（下+上）")
	p.add_argument("tcp", nargs="+")
	common(p)
	return ap


def main(argv=None):
	if hasattr(sys.stdout, "reconfigure"):
		sys.stdout.reconfigure(encoding="utf-8")
	args = build_parser().parse_args(argv)
	try:
		core = TcpCore(find_dll(args.dll))
		try:
			result = {"info": cmd_info, "render": cmd_render, "stack": cmd_stack, "sheet": cmd_sheet}[args.cmd](core, args)
		finally:
			core.close()
	except TcpViewError as exc:
		print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
		return 1
	print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=1))
	return 0


if __name__ == "__main__":
	sys.exit(main())
