# -*- coding: utf-8 -*-
"""
故宫微缩立体模型（沙盘）— 过程化生成 + Cycles 渲染（Blender 5.x, headless）

用法：
  "D:/install/blender/blender.exe" --background --python forbidden-city/build_forbidden_city.py -- \
      [--pct 100] [--samples 128] [--out forbidden-city/output/forbidden_city/forbidden_city.png] [--save]

单位：1 个 Blender 单位 ≈ 10 米。y 轴正方向为北（中轴线），x 轴正方向为东。
"""
import bpy, math, random, sys, time, os
import mathutils

# ----------------------------------------------------------------------------- 参数
argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
def arg(name, default):
    if name in argv:
        return argv[argv.index(name) + 1]
    return default
PCT = int(arg("--pct", 100))
SAMPLES = int(arg("--samples", 128))
HERE = os.path.dirname(os.path.abspath(__file__))
TEX_DIR = os.path.normpath(os.path.join(HERE, "..", "assets", "textures_cc0"))   # ambientCG CC0 贴图（各沙盘共用），见该目录 README.md
OUT = os.path.abspath(arg("--out", os.path.join(HERE, "output", "forbidden_city", "forbidden_city.png")))
SAVE_BLEND = "--save" in argv
WEB = "--export-glb" in argv          # 网页导出模式：树木只记录实例数据
PLANTS = []                           # [kind, variant, x, y, z, height, rot]
random.seed(11)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
COL = bpy.data.collections.new("ForbiddenCity")
scene.collection.children.link(COL)

# ----------------------------------------------------------------------------- 材质
def principled(name, color, rough=0.6, metal=0.0, coat=0.0, spec=0.5, bevel=0.035):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = coat
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = spec
    if bevel > 0:
        bv = m.node_tree.nodes.new("ShaderNodeBevel")
        bv.name = "EdgeBevel"
        bv.samples = 4
        bv.inputs["Radius"].default_value = bevel
        m.node_tree.links.new(bv.outputs["Normal"], bsdf.inputs["Normal"])
    return m

import glob as _glob

def tex_image(folder, kind, noncolor=True):
    """加载 textures_cc0/<folder>/*_<kind>.jpg。"""
    path = _glob.glob(os.path.join(TEX_DIR, folder, f"*_{kind}.jpg"))[0]
    im = bpy.data.images.load(path, check_existing=True)
    if noncolor:
        im.colorspace_settings.name = 'Non-Color'
    return im

def tex_node(nt, folder, kind, scale, coord, noncolor=True, box=True):
    """图像纹理节点：coord 为 'Object'（盒式投影）或 'UV'。"""
    t = nt.nodes.new("ShaderNodeTexImage")
    t.image = tex_image(folder, kind, noncolor)
    t.projection = 'BOX' if (box and coord == 'Object') else 'FLAT'
    t.projection_blend = 0.3
    tc = nt.nodes.get("TexCoordShared") or nt.nodes.new("ShaderNodeTexCoord")
    tc.name = "TexCoordShared"
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (scale, scale, scale)
    nt.links.new(tc.outputs[coord], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], t.inputs["Vector"])
    return t

def tex_bump(nt, disp_node, strength, distance):
    """位移贴图 -> Bump（串联 Bevel 法线）-> BSDF Normal。"""
    pbs = nt.nodes["Principled BSDF"]
    bn = nt.nodes.new("ShaderNodeBump")
    bn.inputs["Strength"].default_value = strength
    bn.inputs["Distance"].default_value = distance
    nt.links.new(disp_node.outputs["Color"], bn.inputs["Height"])
    if base_normal(nt):
        nt.links.new(base_normal(nt), bn.inputs["Normal"])
    nt.links.new(bn.outputs["Normal"], pbs.inputs["Normal"])
    return bn

def map_range(nt, socket, lo, hi):
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["To Min"].default_value = lo
    mr.inputs["To Max"].default_value = hi
    nt.links.new(socket, mr.inputs["Value"])
    return mr.outputs["Result"]

def mul_color(nt, a, b, fac=1.0):
    m = nt.nodes.new("ShaderNodeMix")
    m.data_type = 'RGBA'; m.blend_type = 'MULTIPLY'
    m.inputs["Factor"].default_value = fac
    nt.links.new(a, m.inputs[6]); nt.links.new(b, m.inputs[7])
    return m.outputs[2]

def base_normal(nt):
    """材质里若有 Bevel 节点则返回其法线输出，供 Bump 串联。"""
    n = nt.nodes.get("EdgeBevel")
    return n.outputs["Normal"] if n else None

def noise_mix(mat, c1, c2, scale, detail=4.0, bump=0.0, coord="Object"):
    nt = mat.node_tree
    p = nt.nodes["Principled BSDF"]
    tc = nt.nodes.new("ShaderNodeTexCoord")
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.3
    ramp.color_ramp.elements[0].color = (*c1, 1)
    ramp.color_ramp.elements[1].position = 0.7
    ramp.color_ramp.elements[1].color = (*c2, 1)
    nt.links.new(tc.outputs[coord], n.inputs["Vector"])
    nt.links.new(n.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], p.inputs["Base Color"])
    if bump > 0:
        bn = nt.nodes.new("ShaderNodeBump")
        bn.inputs["Strength"].default_value = bump
        nt.links.new(n.outputs["Fac"], bn.inputs["Height"])
        if base_normal(nt):
            nt.links.new(base_normal(nt), bn.inputs["Normal"])
        nt.links.new(bn.outputs["Normal"], p.inputs["Normal"])
    return mat

COAT_ROUGH = float(arg("--coatrough", 0.32))
def tile_material(name, c1, c2, rough=0.3, coat=0.5):
    """琉璃瓦：RoofingTiles014A 的位移/粗糙度提供筒瓦起伏，颜色按 c1~c2 染色；屋面 UV 让瓦垄顺坡。"""
    m = principled(name, c1, rough=rough, coat=coat)
    nt = m.node_tree
    pbs = nt.nodes["Principled BSDF"]
    # 釉面（清漆层）的粗糙度：默认 0.03 接近镜面，而清漆层不吃凹凸贴图。屋面是平板时没有哪一面正好对着太阳，看不出问题；
    # 换成曲面以后总有一小片的朝向把太阳反射进镜头，成了一根过曝的白针。瓦面有瓦垄起伏，高光本该是一片柔和的光泽
    if "Coat Roughness" in pbs.inputs:
        pbs.inputs["Coat Roughness"].default_value = COAT_ROUGH
    SC = 0.38
    col = tex_node(nt, "RoofingTiles014A", "Color", SC, 'UV', noncolor=False)
    disp = tex_node(nt, "RoofingTiles014A", "Displacement", SC, 'UV')
    rgh = tex_node(nt, "RoofingTiles014A", "Roughness", SC, 'UV')
    ao = tex_node(nt, "RoofingTiles014A", "AmbientOcclusion", SC, 'UV')
    # 贴图明暗（去色）× 噪波染色
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nt.links.new(col.outputs["Color"], bw.inputs["Color"])
    shade = map_range(nt, bw.outputs["Val"], 0.7, 1.3)
    tc = nt.nodes["TexCoordShared"]
    nz = nt.nodes.new("ShaderNodeTexNoise"); nz.inputs["Scale"].default_value = 2.4; nz.inputs["Detail"].default_value = 4.0
    nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.3; ramp.color_ramp.elements[0].color = (*c1, 1)
    ramp.color_ramp.elements[1].position = 0.7; ramp.color_ramp.elements[1].color = (*c2, 1)
    nt.links.new(nz.outputs["Fac"], ramp.inputs["Fac"])
    c = mul_color(nt, ramp.outputs["Color"], shade)
    c = mul_color(nt, c, ao.outputs["Color"], 0.6)
    # 每座屋顶深浅略有不同（新旧、积灰），顺坡再加雨水冲出的暗痕：一色崭新的黄瓦像塑料模型
    geo = nt.nodes.new("ShaderNodeNewGeometry")
    c = mul_color(nt, c, map_range(nt, geo.outputs["Random Per Island"], ROOF_VAR[0], ROOF_VAR[1]))
    st = nt.nodes.new("ShaderNodeTexNoise"); st.inputs["Scale"].default_value = 1.0; st.inputs["Detail"].default_value = 3.0
    smp = nt.nodes.new("ShaderNodeMapping"); smp.inputs["Scale"].default_value = (2.6, 0.22, 1.0)
    nt.links.new(tc.outputs["UV"], smp.inputs["Vector"]); nt.links.new(smp.outputs["Vector"], st.inputs["Vector"])
    c = mul_color(nt, c, map_range(nt, st.outputs["Fac"], ROOF_STREAK[0], ROOF_STREAK[1]))
    nt.links.new(c, pbs.inputs["Base Color"])
    nt.links.new(map_range(nt, rgh.outputs["Color"], rough * 0.6, rough * 1.5), pbs.inputs["Roughness"])
    tex_bump(nt, disp, 1.0, 0.1)
    return m

def arg2(name, default):
    return tuple(float(v) for v in arg(name, default).split(","))
ROOF_VAR = arg2("--roofvar", "0.82,1.08")          # 每座屋顶的明暗范围
ROOF_STREAK = arg2("--roofstreak", "0.70,1.26")    # 顺坡雨痕的明暗范围（噪波集中在中段，实际幅度约一半）
GOLD = tile_material("GlazedGold", (0.93, 0.55, 0.08), (1.0, 0.77, 0.20), rough=0.25, coat=0.6)
GREEN_TILE = tile_material("GlazedGreen", (0.10, 0.32, 0.20), (0.16, 0.42, 0.26))
BLACK_TILE = tile_material("GlazedBlack", (0.05, 0.07, 0.09), (0.09, 0.11, 0.14))
GREY_TILE = tile_material("GreyTile", (0.25, 0.26, 0.28), (0.37, 0.38, 0.40), rough=0.7, coat=0.0)
RED = principled("PalaceRedWall", (0.66, 0.12, 0.07), rough=0.8)
noise_mix(RED, (0.58, 0.10, 0.06), (0.72, 0.15, 0.08), 3.0)
nt = RED.node_tree
_p = nt.nodes["Principled BSDF"]
_src = next(l for l in nt.links if l.to_socket == _p.inputs["Base Color"]).from_socket
_tc = nt.nodes.new("ShaderNodeTexCoord")
_mp = nt.nodes.new("ShaderNodeMapping"); _mp.inputs["Scale"].default_value = (5.0, 5.0, 0.35)
_sn = nt.nodes.new("ShaderNodeTexNoise"); _sn.inputs["Scale"].default_value = 1.0; _sn.inputs["Detail"].default_value = 3.0
nt.links.new(_tc.outputs["Object"], _mp.inputs["Vector"]); nt.links.new(_mp.outputs["Vector"], _sn.inputs["Vector"])
_col = mul_color(nt, _src, map_range(nt, _sn.outputs["Fac"], 0.62, 1.26))          # 竖向的雨痕
_sx = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(_tc.outputs["Object"], _sx.inputs["Vector"])
_bm = nt.nodes.new("ShaderNodeMapRange"); _bm.clamp = True
_bm.inputs["From Min"].default_value = 0.3; _bm.inputs["From Max"].default_value = 0.62
_bm.inputs["To Min"].default_value = 0.66; _bm.inputs["To Max"].default_value = 1.0
nt.links.new(_sx.outputs["Z"], _bm.inputs["Value"])
_col = mul_color(nt, _col, _bm.outputs["Result"])                                  # 墙脚返潮发暗
nt.links.new(_col, _p.inputs["Base Color"])
BODY = principled("HallBody", (0.52, 0.08, 0.05), rough=0.75)
COLUMN = principled("Column", (0.66, 0.11, 0.06), rough=0.55, coat=0.2)
LATTICE = principled("DoorLattice", (0.45, 0.26, 0.07), rough=0.45, coat=0.2)
EAVE = principled("EaveTeal", (0.07, 0.24, 0.30), rough=0.55)
TRIM = principled("GoldTrim", (0.85, 0.62, 0.18), rough=0.35, metal=0.6)
RIDGE = principled("Ridge", (0.26, 0.19, 0.11), rough=0.5)
MARBLE = principled("WhiteMarble", (0.74, 0.71, 0.64), rough=0.5)
nt = MARBLE.node_tree
_c = tex_node(nt, "Marble020", "Color", 0.5, 'Object', noncolor=False)
_r = tex_node(nt, "Marble020", "Roughness", 0.5, 'Object')
_d = tex_node(nt, "Marble020", "Displacement", 0.5, 'Object')
_white = nt.nodes.new("ShaderNodeMix"); _white.data_type = 'RGBA'; _white.blend_type = 'MIX'
_white.inputs["Factor"].default_value = 0.55
_white.inputs[7].default_value = (0.93, 0.92, 0.88, 1)
nt.links.new(_c.outputs["Color"], _white.inputs[6])
_tint = nt.nodes.new("ShaderNodeRGB"); _tint.outputs[0].default_value = (1.12, 1.1, 1.06, 1)
nt.links.new(mul_color(nt, _white.outputs[2], _tint.outputs[0]), nt.nodes["Principled BSDF"].inputs["Base Color"])
nt.links.new(map_range(nt, _r.outputs["Color"], 0.35, 0.7), nt.nodes["Principled BSDF"].inputs["Roughness"])
tex_bump(nt, _d, 0.4, 0.02)
TRUNK = principled("Trunk", (0.22, 0.14, 0.08), rough=0.9)
ROCK = principled("GardenRock", (0.38, 0.36, 0.32), rough=0.9, bevel=0.08)
noise_mix(ROCK, (0.30, 0.28, 0.25), (0.48, 0.46, 0.42), 3.0, bump=0.8)
FINIAL = principled("Finial", (1.0, 0.78, 0.25), rough=0.25, metal=1.0)
GRASS = principled("Grass", (0.33, 0.44, 0.17), rough=0.95, bevel=0)
nt = GRASS.node_tree
_c = tex_node(nt, "Grass004", "Color", 0.8, 'Object', noncolor=False)
_d = tex_node(nt, "Grass004", "Displacement", 0.8, 'Object')
_gn = nt.nodes.new("ShaderNodeTexNoise"); _gn.inputs["Scale"].default_value = 0.35; _gn.inputs["Detail"].default_value = 3.0
nt.links.new(nt.nodes["TexCoordShared"].outputs["Object"], _gn.inputs["Vector"])
_gr = nt.nodes.new("ShaderNodeValToRGB")
_gr.color_ramp.elements[0].color = (0.70, 0.78, 0.50, 1)
_gr.color_ramp.elements[1].color = (1.05, 1.0, 0.85, 1)
nt.links.new(_gn.outputs["Fac"], _gr.inputs["Fac"])
nt.links.new(mul_color(nt, _c.outputs["Color"], _gr.outputs["Color"]), nt.nodes["Principled BSDF"].inputs["Base Color"])
tex_bump(nt, _d, 1.0, 0.06)
DIRT = principled("Dirt", (0.40, 0.33, 0.22), rough=0.95)

STONE = principled("StonePaving", (0.56, 0.53, 0.48), rough=0.9)
nt = STONE.node_tree
_SS = float(arg("--pave", 1.5))      # 原来 0.7：一块石板在图上六米见方，把整座城衬成了玩具
_c = tex_node(nt, "PavingStones128", "Color", _SS, 'Object', noncolor=False)
_r = tex_node(nt, "PavingStones128", "Roughness", _SS, 'Object')
_d = tex_node(nt, "PavingStones128", "Displacement", _SS, 'Object')
_a = tex_node(nt, "PavingStones128", "AmbientOcclusion", _SS, 'Object')
tc = nt.nodes["TexCoordShared"]
# 大片的深浅：几十米一片的新旧色差，再叠一层几米尺度的水渍（原来是泰森多边形的硬边色块）
def _pn(scale, detail=3.0):
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale; n.inputs["Detail"].default_value = detail
    nt.links.new(tc.outputs["Object"], n.inputs["Vector"])
    return n.outputs["Fac"]
# 贴图里相邻石板的色差很大，缩小后成了一片跳动的格子：先往平均灰色上收一半，再乘大片的深浅
_flat = nt.nodes.new("ShaderNodeMix"); _flat.data_type = 'RGBA'; _flat.blend_type = 'MIX'
_flat.inputs["Factor"].default_value = float(arg("--paveflat", 0.55))
_flat.inputs[7].default_value = (0.50, 0.48, 0.44, 1)
nt.links.new(_c.outputs["Color"], _flat.inputs[6])
_col = mul_color(nt, _flat.outputs[2], map_range(nt, _pn(0.10), 0.60, 1.36))
_col = mul_color(nt, _col, map_range(nt, _pn(0.75, 4.0), 0.82, 1.16))
_col = mul_color(nt, _col, _a.outputs["Color"], 0.7)
# 墙根 / 台基脚的接触阴影
ao = nt.nodes.new("ShaderNodeAmbientOcclusion")
ao.inputs["Distance"].default_value = 1.2
ao.samples = 4
_col = mul_color(nt, _col, ao.outputs["Color"], 0.5)
_tint = nt.nodes.new("ShaderNodeRGB"); _tint.outputs[0].default_value = (1.12, 1.10, 1.06, 1)
_col = mul_color(nt, _col, _tint.outputs[0])
nt.links.new(_col, nt.nodes["Principled BSDF"].inputs["Base Color"])
nt.links.new(map_range(nt, _r.outputs["Color"], 0.6, 0.95), nt.nodes["Principled BSDF"].inputs["Roughness"])
tex_bump(nt, _d, 0.7, 0.04)

LEAF = principled("Leaf", (0.20, 0.38, 0.16), rough=0.9, bevel=0)
if "Subsurface Weight" in LEAF.node_tree.nodes["Principled BSDF"].inputs:
    LEAF.node_tree.nodes["Principled BSDF"].inputs["Subsurface Weight"].default_value = 0.15
    LEAF.node_tree.nodes["Principled BSDF"].inputs["Subsurface Radius"].default_value = (0.3, 0.5, 0.1)
nt = LEAF.node_tree
oi = nt.nodes.new("ShaderNodeObjectInfo")
ramp = nt.nodes.new("ShaderNodeValToRGB")
ramp.color_ramp.elements[0].color = (0.08, 0.24, 0.07, 1)
ramp.color_ramp.elements[1].color = (0.34, 0.48, 0.14, 1)
n2 = nt.nodes.new("ShaderNodeTexNoise")
n2.inputs["Scale"].default_value = 28.0
n2.inputs["Detail"].default_value = 6.0
bn = nt.nodes.new("ShaderNodeBump")
bn.inputs["Strength"].default_value = 0.9
bn.inputs["Distance"].default_value = 0.08
nt.links.new(oi.outputs["Random"], ramp.inputs["Fac"])
nt.links.new(ramp.outputs["Color"], nt.nodes["Principled BSDF"].inputs["Base Color"])
nt.links.new(n2.outputs["Fac"], bn.inputs["Height"])
nt.links.new(bn.outputs["Normal"], nt.nodes["Principled BSDF"].inputs["Normal"])

# 地形切面：Rock051 层状岩贴图 + 高度分层染色 + 裂缝凹凸
EARTH = principled("EarthCut", (0.40, 0.29, 0.19), rough=0.95, bevel=0)
nt = EARTH.node_tree
p = nt.nodes["Principled BSDF"]
_c = tex_node(nt, "Rock051", "Color", 0.14, 'Object', noncolor=False)
_r = tex_node(nt, "Rock051", "Roughness", 0.14, 'Object')
_d = tex_node(nt, "Rock051", "Displacement", 0.14, 'Object')
tc = nt.nodes["TexCoordShared"]
wave = nt.nodes.new("ShaderNodeTexWave")
wave.wave_type = 'BANDS'
wave.bands_direction = 'Z'
wave.inputs["Scale"].default_value = 0.45
wave.inputs["Distortion"].default_value = 4.0
wave.inputs["Detail"].default_value = 3.0
wave.inputs["Detail Scale"].default_value = 1.5
nt.links.new(tc.outputs["Object"], wave.inputs["Vector"])
ramp = nt.nodes.new("ShaderNodeValToRGB")
ramp.color_ramp.elements[0].position = 0.15
ramp.color_ramp.elements[0].color = (1.9, 1.4, 0.95, 1)
ramp.color_ramp.elements[1].position = 0.85
ramp.color_ramp.elements[1].color = (3.4, 3.0, 2.4, 1)
e = ramp.color_ramp.elements.new(0.5); e.color = (2.8, 2.3, 1.7, 1)
nt.links.new(wave.outputs["Fac"], ramp.inputs["Fac"])
_col = mul_color(nt, _c.outputs["Color"], ramp.outputs["Color"])
nt.links.new(_col, p.inputs["Base Color"])
nt.links.new(map_range(nt, _r.outputs["Color"], 0.7, 1.0), p.inputs["Roughness"])
bn = tex_bump(nt, _d, 1.2, 0.5)
# 大尺度裂缝（Voronoi 边缘）
cr = nt.nodes.new("ShaderNodeTexVoronoi")
cr.feature = 'DISTANCE_TO_EDGE'
cr.inputs["Scale"].default_value = 0.35
nt.links.new(tc.outputs["Object"], cr.inputs["Vector"])
crr = nt.nodes.new("ShaderNodeValToRGB")
crr.color_ramp.elements[0].position = 0.0
crr.color_ramp.elements[1].position = 0.12
crb = nt.nodes.new("ShaderNodeBump")
crb.inputs["Strength"].default_value = 0.8
crb.inputs["Distance"].default_value = 0.8
nt.links.new(cr.outputs["Distance"], crr.inputs["Fac"])
nt.links.new(crr.outputs["Color"], crb.inputs["Height"])
nt.links.new(crb.outputs["Normal"], bn.inputs["Normal"])

# ----------------------------------------------------------------------------- 网格构建器
class B:
    def __init__(self, name):
        self.name, self.v, self.f, self.m, self.mats = name, [], [], [], []
        self.uv = []   # 每面的 [(u, v), ...] 或 None
    def mi(self, mat):
        if mat not in self.mats:
            self.mats.append(mat)
        return self.mats.index(mat)
    def add(self, verts, faces, mat, uvs=None):
        off = len(self.v)
        self.v.extend(verts)
        self.f.extend(tuple(i + off for i in f) for f in faces)
        self.m.extend([self.mi(mat)] * len(faces))
        self.uv.extend(uvs if uvs is not None else [None] * len(faces))
    def build(self, loc=(0, 0, 0), rot=0.0, smooth=False):
        me = bpy.data.meshes.new(self.name)
        me.from_pydata(self.v, [], self.f)
        for mat in self.mats:
            me.materials.append(mat)
        for poly, mi in zip(me.polygons, self.m):
            poly.material_index = mi
        if smooth:
            me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
        if any(u is not None for u in self.uv):
            uvl = me.uv_layers.new(name="UVMap")
            data = uvl.data
            for poly, fuv in zip(me.polygons, self.uv):
                if fuv is None:
                    for li in poly.loop_indices:
                        co = me.vertices[me.loops[li].vertex_index].co
                        data[li].uv = (co.x, co.y)
                else:
                    for k, li in enumerate(poly.loop_indices):
                        data[li].uv = fuv[k]
        me.update()
        ob = bpy.data.objects.new(self.name, me)
        ob.location = loc
        ob.rotation_euler = (0, 0, rot)
        COL.objects.link(ob)
        return ob

def box_geo(cx, cy, z0, w, d, h):
    hw, hd, z1 = w / 2, d / 2, z0 + h
    v = [(cx - hw, cy - hd, z0), (cx + hw, cy - hd, z0), (cx + hw, cy + hd, z0), (cx - hw, cy + hd, z0),
         (cx - hw, cy - hd, z1), (cx + hw, cy - hd, z1), (cx + hw, cy + hd, z1), (cx - hw, cy + hd, z1)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return v, f

def box(b, cx, cy, z0, w, d, h, mat):
    v, f = box_geo(cx, cy, z0, w, d, h)
    b.add(v, f, mat)

def prism(b, cx, cy, z0, r, h, mat, n=8):
    v = [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n), z0) for i in range(n)]
    v += [(x, y, z0 + h) for (x, y, _) in v]
    f = [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    f.append(tuple(range(n, 2 * n)))
    f.append(tuple(reversed(range(n))))
    b.add(v, f, mat)

def rod(b, p0, p1, t, mat, lift=0.0):
    """两点之间的细方杆（垂脊）。"""
    p0, p1 = mathutils.Vector(p0), mathutils.Vector(p1)
    d = (p1 - p0).normalized()
    up = mathutils.Vector((0, 0, 1))
    side = d.cross(up)
    if side.length < 1e-4:
        side = mathutils.Vector((1, 0, 0))
    side.normalize()
    nrm = side.cross(d).normalized()
    if nrm.z < 0:
        nrm = -nrm
    v = []
    for p in (p0, p1):
        base = p + nrm * lift
        v += [tuple(base - side * t), tuple(base + side * t), tuple(base + side * t + nrm * t * 1.6),
              tuple(base - side * t + nrm * t * 1.6)]
    f = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (0, 3, 2, 1), (4, 5, 6, 7)]
    b.add(v, f, mat)

def _face_uv(verts, face):
    """屋面 UV：u 沿檐口方向（按法线自动取 x 或 y），v 为顺坡高度。"""
    a, b2, c = (mathutils.Vector(verts[i]) for i in face[:3])
    nrm = (b2 - a).cross(c - a)
    use_y = abs(nrm.x) > abs(nrm.y)
    return [((verts[i][1] if use_y else verts[i][0]), verts[i][2] * 1.7) for i in face]

def _roof_shell(b, outer, upper, faces, mat, t=0.13):
    top = outer + upper
    bot = [(x, y, z - t) for (x, y, z) in top]
    n = len(top)
    fs = list(faces)
    fs += [tuple(n + i for i in reversed(f)) for f in faces]
    for i in range(8):
        j = (i + 1) % 8
        fs.append((i, n + i, n + j, j))
    allv = top + bot
    b.add(allv, fs, mat, uvs=[_face_uv(allv, f) for f in fs])

def eave_loop(w, d, z, curl):
    hw, hd = w / 2, d / 2
    return [(-hw, -hd, z + curl), (0, -hd, z), (hw, -hd, z + curl), (hw, 0, z),
            (hw, hd, z + curl), (0, hd, z), (-hw, hd, z + curl), (-hw, 0, z)]

CURVED_MIN = 4.0      # 屋顶短边不小于这个数的殿宇用曲面屋顶；小廊庑、门房拉近了也看不出差别，保持三点檐口（网页模型不白白变大）
N_CURVED = [0, 0]     # [曲面屋顶数, 旧式屋顶数]

def curved_roof(b, cx, cy, z, w, d, ux, uy, rise, mat, t=0.13):
    """矩形平面的曲面屋顶。檐口半宽 w/2、d/2；上沿半宽 ux、uy（uy = 0 是庑殿顶的正脊，ux = uy = 0 是攒尖，
    都不为 0 是重檐的下檐）。檐口每边分段：越靠近屋角抬得越高（起翘）、伸得越远（出翘），按三次方收在角上，中段平直；
    屋面自檐口到上沿分排，中间下凹（举折）。垂脊跟着曲面走，大殿的垂脊下段有一排脊兽；檐底青绿，檐口一圈深色。
    官式建筑的翘角比南方的平缓，起翘取短边的 8.5%（真实比例更小，微缩模型里要略夸张才读得出来）。返回四条垂脊的顶点（给正脊、正吻用）。"""
    hw, hd = w / 2, d / 2
    short = min(w, d)
    big = short >= 6.0
    seg, rows = (8, 4) if big else (6, 3)
    curl, flare, sag = 0.085 * short, 0.04 * short, 0.14
    n = 4 * seg
    def pt(k, i, r):
        sg = -1.0 + 2.0 * i / seg
        a = abs(sg) ** 3
        v = r / rows
        # 起翘、出翘只留在檐口附近，往上按平方消失：翘角是檐口的事，屋面上半截应当是平顺的
        fade = (1 - v) ** 2
        fl = flare * a * fade
        e = ((sg * hw, -hd), (hw, sg * hd), (-sg * hw, hd), (-hw, -sg * hd))[k]
        o = ((sg * fl, -fl), (fl, sg * fl), (-sg * fl, fl), (-fl, -sg * fl))[k]
        u = ((sg * ux, -uy), (ux, sg * uy), (-sg * ux, uy), (-ux, -sg * uy))[k]
        x, y = e[0] + (u[0] - e[0]) * v + o[0], e[1] + (u[1] - e[1]) * v + o[1]
        zz = z + curl * a * fade + rise * v - sag * rise * math.sin(math.pi * v)
        along = (x, y, -x, -y)[k]
        return (cx + x, cy + y, zz), (along, 1.7 * (z + rise * v))
    top = [pt(k, i, r)[0] for r in range(rows + 1) for k in range(4) for i in range(seg)]
    def vid(r, j):
        return r * n + (j % n)
    faces, uvs = [], []
    for r in range(rows):
        for k in range(4):
            for i in range(seg):
                j = k * seg + i
                q = [(vid(r, j), pt(k, i, r)), (vid(r, j + 1), pt(k, i + 1, r)), (vid(r + 1, j + 1), pt(k, i + 1, r + 1)), (vid(r + 1, j), pt(k, i, r + 1))]
                # 上沿收成一个点（山面、攒尖）时这一格是三角形：去掉重合的顶点
                keep_q = [q[0]]
                for item in q[1:]:
                    if all(math.dist(item[1][0], kq[1][0]) > 1e-6 for kq in keep_q):
                        keep_q.append(item)
                if len(keep_q) < 3:
                    continue
                faces.append(tuple(i_ for (i_, _) in keep_q))
                uvs.append([p_[1] for (_, p_) in keep_q])
    b.add(top, faces, mat, uvs=uvs)
    bot = [(x, y, zz - t) for (x, y, zz) in top]
    b.add(bot, [tuple(reversed(f)) for f in faces], EAVE)                       # 檐底：青绿彩画的椽望
    ring = top[:n] + bot[:n]
    b.add(ring, [(j, n + j, n + (j + 1) % n, (j + 1) % n) for j in range(n)], RIDGE)   # 檐口
    rt = 0.10 if big else 0.075
    ends = []
    for k in range(4):                                                          # 垂脊
        pts = [top[vid(r, k * seg)] for r in range(rows + 1)]
        for a_, b_ in zip(pts[:-1], pts[1:]):
            rod(b, a_, b_, rt, RIDGE, lift=0.015)
        ends.append(pts[-1])
        c0, c1 = mathutils.Vector(pts[0]), mathutils.Vector(pts[1])
        if big:                                                                 # 脊兽：垂脊下段一排小兽，最前面是仙人
            dv = (c1 - c0)
            L = dv.length
            for q_ in range(5):
                p_ = c0 + dv * ((0.10 + 0.17 * q_) / max(L, 1e-6) * min(L, 1.0))
                hq = 0.13 + 0.015 * q_
                box(b, p_.x, p_.y, p_.z + rt * 1.6, 0.09, 0.09, hq, RIDGE)
    return ends

def hip_roof(b, cx, cy, z, w, d, h, mat=GOLD, ridge=0.55, curl=0.16, ridge_beam=True):
    rw = w / 2 * ridge
    if min(w, d) >= CURVED_MIN:
        N_CURVED[0] += 1
        curved_roof(b, cx, cy, z, w, d, rw, 0.0, h, mat)
        if ridge_beam:
            if rw > 1e-6:                                                    # 正脊、两端的正吻（吻身 + 向内卷的吻尾）
                box(b, cx, cy, z + h - 0.08, rw * 2 + 0.3, 0.24, 0.26, RIDGE)
                for sx in (-1, 1):
                    box(b, cx + sx * (rw + 0.1), cy, z + h + 0.1, 0.3, 0.28, 0.42, RIDGE)
                    box(b, cx + sx * (rw - 0.02), cy, z + h + 0.44, 0.22, 0.2, 0.16, RIDGE)
            else:                                                           # 攒尖：宝顶
                box(b, cx, cy, z + h - 0.05, 0.3, 0.3, 0.3, RIDGE)       # 和旧屋顶同样大小：做大了金属反光是一根白刺
                prism(b, cx, cy, z + h + 0.2, 0.12, 0.35, FINIAL)
        return
    N_CURVED[1] += 1
    outer = [(x + cx, y + cy, zz) for (x, y, zz) in eave_loop(w, d, z, curl)]
    upper = [(cx - rw, cy, z + h), (cx + rw, cy, z + h)]
    faces = [(0, 1, 8), (1, 2, 9), (2, 3, 9), (3, 4, 9), (4, 5, 9), (5, 6, 8), (6, 7, 8), (7, 0, 8)]
    if rw > 1e-6:
        faces += [(1, 9, 8), (5, 8, 9)]
    _roof_shell(b, outer, upper, faces, mat)
    rt = 0.045 + 0.01 * h
    for ci, ri in ((0, 0), (6, 0), (2, 1), (4, 1)):
        rod(b, outer[ci], upper[ri], rt, RIDGE, lift=0.01)
    if ridge_beam:
        if rw > 1e-6:
            box(b, cx, cy, z + h - 0.06, rw * 2 + 0.25, 0.2, 0.2, RIDGE)
            box(b, cx - rw - 0.1, cy, z + h + 0.1, 0.22, 0.22, 0.22, RIDGE)
            box(b, cx + rw + 0.1, cy, z + h + 0.1, 0.22, 0.22, 0.22, RIDGE)
        else:
            box(b, cx, cy, z + h - 0.05, 0.3, 0.3, 0.3, RIDGE)
            prism(b, cx, cy, z + h + 0.2, 0.12, 0.35, FINIAL)

def skirt_roof(b, cx, cy, z, w, d, inset, rise, mat=GOLD, curl=0.16):
    if min(w, d) >= CURVED_MIN:
        N_CURVED[0] += 1
        curved_roof(b, cx, cy, z, w, d, w / 2 - inset, d / 2 - inset, rise, mat)
        return
    N_CURVED[1] += 1
    outer = [(x + cx, y + cy, zz) for (x, y, zz) in eave_loop(w, d, z, curl)]
    wi, di = w / 2 - inset, d / 2 - inset
    upper = [(cx - wi, cy - di, z + rise), (cx + wi, cy - di, z + rise),
             (cx + wi, cy + di, z + rise), (cx - wi, cy + di, z + rise)]
    faces = [(0, 1, 8), (1, 2, 9), (1, 9, 8), (2, 3, 9), (3, 4, 10), (3, 10, 9),
             (4, 5, 10), (5, 6, 11), (5, 11, 10), (6, 7, 11), (7, 0, 8), (7, 8, 11)]
    _roof_shell(b, outer, upper, faces, mat)
    for ci, ui in ((0, 0), (2, 1), (4, 2), (6, 3)):
        rod(b, outer[ci], upper[ui], 0.045, RIDGE, lift=0.01)

def balustrade(b, pts, z, step=0.75, skip=None, closed=True):
    n = len(pts)
    segs = range(n) if closed else range(n - 1)
    for i in segs:
        (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % n]
        L = math.hypot(x1 - x0, y1 - y0)
        k = max(1, int(L / step))
        for j in range(k + 1):
            t = j / k
            x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            if skip and skip(x, y):
                continue
            box(b, x, y, z, 0.11, 0.11, 0.34, MARBLE)
            box(b, x, y, z + 0.34, 0.15, 0.15, 0.08, MARBLE)
        if x0 == x1:
            box(b, x0, (y0 + y1) / 2, z + 0.16, 0.06, L, 0.1, MARBLE)
        else:
            box(b, (x0 + x1) / 2, y0, z + 0.16, L, 0.06, 0.1, MARBLE)

def stairs(b, cx, cy, z0, w, h, steps=4, dir=-1):
    for i in range(steps):
        hh = h * (steps - i) / steps
        box(b, cx, cy + dir * (0.28 * i + 0.14), z0, w, 0.3, hh, MARBLE)

FLOOR = 0.3
HS, HZ = 1.7, 1.85   # 宫殿平面 / 高度放大系数

def hall(b, cx, cy, w, d, body_h, double=False, plat_h=0.35, plat_pad=0.5, roof_h=None,
         roof_mat=GOLD, pyramid=False, stair=True, z0=FLOOR, wall_mat=BODY, ridge=0.55, rail=None):
    w, d, body_h = w * HS, d * HS, body_h * HZ
    if roof_h is not None:
        roof_h *= HZ
    if rail is None:
        rail = plat_h >= 0.3
    z = z0
    if plat_h > 0:
        pw, pd = w + 2 * plat_pad, d + 2 * plat_pad
        box(b, cx, cy, z, pw, pd, plat_h, MARBLE)
        if stair:
            stairs(b, cx, cy - pd / 2, z, min(w * 0.4, 3.0), plat_h, steps=3 if plat_h < 0.4 else 4)
        if rail:
            sw = min(w * 0.4, 3.0) / 2 + 0.1
            balustrade(b, [(cx - pw / 2, cy - pd / 2), (cx + pw / 2, cy - pd / 2), (cx + pw / 2, cy + pd / 2),
                           (cx - pw / 2, cy + pd / 2)], z + plat_h,
                       skip=(lambda x, y: abs(x - cx) < sw and abs(y - (cy - pd / 2)) < 0.05) if stair else None)
        z += plat_h
    over = 0.4 + 0.12 * body_h
    if roof_h is None:
        roof_h = 0.42 * d + 0.3
    if pyramid:
        ridge = 0.0

    def body(z, w, d, h):
        inset = 0.26
        box(b, cx, cy, z, w - 0.2, d - 2 * inset, h, wall_mat)
        n = max(3, int(round(w / 0.95)) + 1)
        r = 0.07 + 0.012 * h
        for i in range(n):
            x = cx - w / 2 + 0.18 + (w - 0.36) * i / (n - 1)
            prism(b, x, cy - d / 2 + 0.1, z, r, h, COLUMN)
            prism(b, x, cy + d / 2 - 0.1, z, r, h, COLUMN)
        box(b, cx, cy - d / 2 + inset - 0.03, z + 0.1, w - 0.7, 0.06, h * 0.72, LATTICE)
        box(b, cx, cy + d / 2 - inset + 0.03, z + 0.1, w - 0.7, 0.06, h * 0.72, LATTICE)
        box(b, cx, cy, z + h - 0.2, w + 0.1, d + 0.1, 0.1, TRIM)
        box(b, cx, cy, z + h - 0.1, w + 0.16, d + 0.16, 0.18, EAVE)

    if double:
        h1 = body_h * 0.55
        body(z, w, d, h1)
        skirt_roof(b, cx, cy, z + h1 + 0.08, w + 2 * over, d + 2 * over, inset=over + 0.5, rise=0.48, mat=roof_mat)
        z2 = z + h1 + 0.56
        w2, d2 = w - 1.0, d - 1.0
        h2 = body_h * 0.45
        body(z2 - 0.08, w2, d2, h2 + 0.08)
        hip_roof(b, cx, cy, z2 + h2 + 0.08, w2 + 2 * over, d2 + 2 * over, roof_h, roof_mat, ridge=ridge)
    else:
        body(z, w, d, body_h)
        hip_roof(b, cx, cy, z + body_h + 0.08, w + 2 * over, d + 2 * over, roof_h, roof_mat, ridge=ridge)

def pavilion(b, cx, cy, size, body_h, z0=FLOOR, double=True, roof_mat=GOLD, plat_h=0.2):
    hall(b, cx, cy, size, size, body_h, double=double, plat_h=plat_h, plat_pad=0.25, pyramid=True,
         roof_h=size * 0.6, roof_mat=roof_mat, stair=False, z0=z0, rail=False)

_WALL_N = [0]
def wall(b, x0, y0, x1, y1, h=0.7, t=0.45, z0=FLOOR, cap=GOLD):
    # 每段墙的厚度和高度各差几毫米：两段墙在转角相叠、或两个院子共用同一道墙时，面就不会完全重合
    # （完全重合的面互相遮光，渲染成纯黑的方块）。差值按序号取，不动随机数。
    k = _WALL_N[0]; _WALL_N[0] += 1
    t = t + 0.002 * (k % 53)
    h = h + 0.0015 * ((k * 17) % 61)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    w = abs(x1 - x0) + t if x0 != x1 else t
    d = abs(y1 - y0) + t if y0 != y1 else t
    box(b, cx, cy, z0, w, d, h, RED)
    box(b, cx, cy, z0 + h, w + 0.16, d + 0.16, 0.1, cap)
    box(b, cx, cy, z0 + h + 0.1, w + 0.04, d + 0.04, 0.06, RIDGE)

def wall_ring(b, x0, y0, x1, y1, h=0.7, t=0.45, z0=FLOOR, gate=True):
    wall(b, x0, y0, x1, y0, h, t, z0); wall(b, x0, y1, x1, y1, h, t, z0)
    wall(b, x0, y0, x0, y1, h, t, z0); wall(b, x1, y0, x1, y1, h, t, z0)
    if gate:
        cx = (x0 + x1) / 2
        hall(b, cx, y0, 1.3, 0.75, 0.5, plat_h=0.0, roof_h=0.5, stair=False, z0=z0)


# ----------------------------------------------------------------------------- 树木模型库（Poly Haven CC0，assets/polyhaven/models/）
def rgb(nt, c):
    n = nt.nodes.new("ShaderNodeRGB")
    n.outputs[0].default_value = (*c, 1)
    return n.outputs[0]

def mix_rgb(nt, a, b, fac=1.0, blend='MIX'):
    m = nt.nodes.new("ShaderNodeMix")
    m.data_type = 'RGBA'; m.blend_type = blend
    if isinstance(fac, (int, float)):
        m.inputs["Factor"].default_value = fac
    else:
        nt.links.new(fac, m.inputs["Factor"])
    nt.links.new(a, m.inputs[6]); nt.links.new(b, m.inputs[7])
    return m.outputs[2]

# 筒子河和内金水河的水：与苏州园林的池水同一做法。水体色（平法线漫反射，不随波纹明暗，仍接收投影）之上
# 叠加菲涅耳加权的镜面倒影，波纹只扰动倒影；近岸略透。原来是一个青色的 Principled 平面，像泳池。
WATER = principled("PondWater", (0.085, 0.125, 0.085), rough=0.03, spec=0.85, bevel=0)   # Principled 只留给网页导出读颜色
MOAT_BED = principled("MoatBed", (0.105, 0.115, 0.075), rough=0.95, bevel=0)
RIVER_WEB = principled("JinShuiHe", (0.085, 0.125, 0.085), rough=0.08, spec=0.8, bevel=0)   # 只在网页导出时用
W_NEAR = arg2("--wnear", "0.100,0.140,0.085")      # 水体色：近岸 / 河心 / 岸线
W_DEEP = arg2("--wdeep", "0.052,0.088,0.060")
W_SHORE = arg2("--wshore", "0.17,0.19,0.12")
W_REFL = arg2("--wrefl", "0.22,0.85")              # 倒影权重：正视 / 掠视
def _water_material():
    nt = WATER.node_tree
    out = nt.nodes["Material Output"]
    for l in [l for l in nt.links if l.to_node == out]:
        nt.links.remove(l)
    tc = nt.nodes.new("ShaderNodeTexCoord")
    def mr(sock, lo, hi, fmin=0.0, fmax=1.0):
        n = nt.nodes.new("ShaderNodeMapRange"); n.clamp = True
        n.inputs["From Min"].default_value = fmin; n.inputs["From Max"].default_value = fmax
        n.inputs["To Min"].default_value = lo; n.inputs["To Max"].default_value = hi
        nt.links.new(sock, n.inputs["Value"])
        return n.outputs["Result"]
    def mt(op, a, b):
        n = nt.nodes.new("ShaderNodeMath"); n.operation = op
        for i, v in enumerate((a, b)):
            if isinstance(v, (int, float)):
                n.inputs[i].default_value = v
            else:
                nt.links.new(v, n.inputs[i])
        return n.outputs[0]
    def nz(scale, detail=3.0, dist=0.0):
        n = nt.nodes.new("ShaderNodeTexNoise")
        n.inputs["Scale"].default_value = scale; n.inputs["Detail"].default_value = detail
        n.inputs["Distortion"].default_value = dist
        nt.links.new(tc.outputs["Object"], n.inputs["Vector"])
        return n.outputs["Fac"]
    def bump(height, strength, distance, prev=None):
        n = nt.nodes.new("ShaderNodeBump")
        n.inputs["Distance"].default_value = distance
        if isinstance(strength, (int, float)):
            n.inputs["Strength"].default_value = strength
        else:
            nt.links.new(strength, n.inputs["Strength"])
        nt.links.new(height, n.inputs["Height"])
        if prev is not None:
            nt.links.new(prev, n.inputs["Normal"])
        return n.outputs["Normal"]
    def mixs(fac, a, b):
        n = nt.nodes.new("ShaderNodeMixShader")
        nt.links.new(fac, n.inputs[0]); nt.links.new(a, n.inputs[1]); nt.links.new(b, n.inputs[2])
        return n.outputs[0]
    sa = nt.nodes.new("ShaderNodeAttribute"); sa.attribute_name = "shore"
    sc = nt.nodes.new("ShaderNodeSeparateColor")
    nt.links.new(sa.outputs["Color"], sc.inputs["Color"])
    sh, deep = sc.outputs[0], sc.outputs[1]
    calm = mr(nz(0.30, 3.0, 0.6), 0.0, 1.0, 0.40, 0.58)          # 几十米尺度的平静 / 微皱斑块
    ruf = mt('SUBTRACT', 1.0, calm)
    nrm = bump(nz(9.0, 3.0, 0.3), mr(ruf, 0.02, 0.22), 0.02, prev=bump(nz(2.4, 3.0, 0.5), 0.05, 0.1))
    bodyc = mix_rgb(nt, rgb(nt, W_NEAR), rgb(nt, W_DEEP), deep, 'MIX')
    bodyc = mix_rgb(nt, bodyc, rgb(nt, W_SHORE), mr(sh, 0.0, 0.7), 'MIX')
    bodyc = mul_color(nt, bodyc, mr(nz(0.9, 3.0, 0.6), 0.80, 1.20))
    body = nt.nodes.new("ShaderNodeBsdfDiffuse")
    nt.links.new(bodyc, body.inputs["Color"])
    gl = nt.nodes.new("ShaderNodeBsdfGlossy")
    gl.inputs["Color"].default_value = (0.76, 0.90, 0.74, 1)
    nt.links.new(mr(ruf, 0.010, 0.075), gl.inputs["Roughness"])
    nt.links.new(nrm, gl.inputs["Normal"])
    fr = nt.nodes.new("ShaderNodeFresnel")
    fr.inputs["IOR"].default_value = 1.33
    nt.links.new(nrm, fr.inputs["Normal"])
    surf = mixs(mr(fr.outputs["Fac"], W_REFL[0], W_REFL[1], 0.02, 0.30), body.outputs[0], gl.outputs[0])
    tr = nt.nodes.new("ShaderNodeBsdfTransparent")
    tr.inputs["Color"].default_value = (0.74, 0.88, 0.76, 1)
    shal = mixs(mr(sh, 0.12, 0.45, 0.30, 1.0), surf, tr.outputs[0])
    lp = nt.nodes.new("ShaderNodeLightPath")
    nt.links.new(mixs(lp.outputs["Is Shadow Ray"], shal, tr.outputs[0]), out.inputs["Surface"])
_water_material()

BRONZE = principled("Bronze", (0.21, 0.15, 0.08), rough=0.45, metal=0.75, bevel=0)
CROWD_RGB = [(0.62, 0.12, 0.10), (0.80, 0.78, 0.72), (0.14, 0.22, 0.42), (0.10, 0.10, 0.11), (0.78, 0.60, 0.16),
             (0.74, 0.40, 0.46), (0.42, 0.44, 0.46), (0.16, 0.38, 0.36), (0.88, 0.86, 0.82), (0.30, 0.18, 0.12)]
# 人偶只用一个材质，颜色取网格上的逐顶点属性 figc：衣服、皮肤、头发各一种颜色，四十来种人偶不必配四十套材质
FIGURE = principled("Figure", (1.0, 1.0, 1.0), rough=0.85, bevel=0)
_fa = FIGURE.node_tree.nodes.new("ShaderNodeAttribute")
_fa.attribute_name = "figc"
FIGURE.node_tree.links.new(_fa.outputs["Vector"],
                           next(n for n in FIGURE.node_tree.nodes if n.type == 'BSDF_PRINCIPLED').inputs["Base Color"])
FIG_INST = {}      # 网页版实例：库物体名 -> [[x, y, z, sx, sy, sz, rx, ry, rz], ...]
SKIN_RGB = (0.72, 0.52, 0.40)

def figure_mesh(name, kind, top, bottom, hair, hat, extra, R):
    """一个沙盘人偶的网格，按真人的米数搭（身高约 1.72），脚底在 z = 0，脸朝 −y；摆放时再整体缩放。
    kind: stand 站 / walk 走 / photo 举着手机拍照 / child 孩子 / dress 长裙 / parasol 打伞 / guide 举小旗的导游。
    hat: None / ('sun', 颜色) 宽檐遮阳帽 / ('cap', 颜色) 棒球帽。extra: 背包、伞面、小旗的颜色。
    做成人偶的比例：头略大、身子和腿比真人粗一圈，缩到沙盘上才读得出来。"""
    V, F, C = [], [], []
    def add(vs, fs, col):
        o = len(V)
        V.extend(vs)
        F.extend(tuple(i + o for i in f) for f in fs)
        C.extend([col] * len(vs))
    def tube(rings, col, n=6, cap0=True, cap1=True):
        vs, fs = [], []
        for (cx, cy, z, rx, ry) in rings:
            vs += [(cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n), z) for i in range(n)]
        for k in range(len(rings) - 1):
            for i in range(n):
                j = (i + 1) % n
                fs.append((k * n + i, k * n + j, (k + 1) * n + j, (k + 1) * n + i))
        if cap0:
            fs.append(tuple(reversed(range(n))))
        if cap1:
            fs.append(tuple(range((len(rings) - 1) * n, len(rings) * n)))
        add(vs, fs, col)
    def limb(p0, p1, r0, r1, col):
        p0, p1 = mathutils.Vector(p0), mathutils.Vector(p1)
        d = (p1 - p0).normalized()
        a = mathutils.Vector((0, 1, 0)) if abs(d.y) < 0.9 else mathutils.Vector((1, 0, 0))
        s = d.cross(a).normalized()
        t = d.cross(s)
        vs = []
        for p, r in ((p0, r0), (p1, r1)):
            vs += [tuple(p + (s + t) * r), tuple(p + (-s + t) * r), tuple(p + (-s - t) * r), tuple(p + (s - t) * r)]
        add(vs, [(i, (i + 1) % 4, 4 + (i + 1) % 4, 4 + i) for i in range(4)] + [(3, 2, 1, 0), (4, 5, 6, 7)], col)
    ch = kind == 'child'
    q = 0.66 if ch else 1.0                  # 身体
    hq = 0.88 if ch else 1.0                 # 头：孩子的头不按身体缩
    walk = kind in ('walk', 'guide', 'parasol') or (ch and R.random() < 0.5)
    hip, sh = 0.84 * q, 1.38 * q
    st = 0.22 * q if walk else 0.0
    if kind == 'dress':
        tube([(0, 0, 0.26, 0.37, 0.34), (0, 0, 0.62, 0.29, 0.26), (0, 0, 0.98, 0.24, 0.19)], top, cap1=False)
        for sg in (-1, 1):
            limb((sg * 0.10, 0, 0.28), (sg * 0.10, -0.02, 0.0), 0.07, 0.065, SKIN_RGB)
        z0 = 0.98
    else:
        for sg in (-1, 1):
            limb((sg * 0.12 * q, 0, hip), (sg * 0.125 * q, -sg * st, 0.0), 0.125 * q, 0.10 * q, bottom)
        z0 = hip - 0.24 * q                    # 上衣盖过胯：从上往下看，衣服的颜色占大头
    tube([(0, 0, z0, 0.255 * q, 0.20 * q), (0, 0, sh, 0.29 * q, 0.20 * q), (0, 0, sh + 0.06 * q, 0.12 * q, 0.11 * q)], top, cap0=True)
    for sg in (-1, 1):                        # 胳膊和手
        s0 = (sg * 0.34 * q, 0.0, sh - 0.03 * q)
        if kind == 'photo':
            h1 = (sg * 0.10, -0.36, sh + 0.14)
        elif kind == 'parasol' and sg == 1:
            h1 = (0.24, -0.20, sh - 0.12)
        elif kind == 'guide' and sg == 1:
            h1 = (0.34, -0.06, sh + 0.44)
        elif walk:
            h1 = (sg * 0.36 * q, sg * 0.20 * q, hip + 0.02 * q)
        else:
            h1 = (sg * 0.37 * q, -0.03 * q, hip - 0.02 * q)
        limb(s0, h1, 0.082 * q, 0.068 * q, top)
        dv = (mathutils.Vector(h1) - mathutils.Vector(s0)).normalized()
        limb(h1, tuple(mathutils.Vector(h1) + dv * 0.10 * q), 0.062 * q, 0.055 * q, SKIN_RGB)
    rh = 0.165 * hq
    zc = sh + 0.06 * q + rh * 0.98
    tube([(0, 0, zc - rh * 0.95, rh * 0.55, rh * 0.55), (0, 0, zc - rh * 0.4, rh, rh), (0, 0, zc + rh * 0.4, rh, rh),
          (0, 0, zc + rh * 0.95, rh * 0.55, rh * 0.55)], SKIN_RGB)
    lo = 0.9 if kind == 'dress' else 0.05      # 长裙的留长发
    tube([(0, 0.035 * hq, zc - rh * lo, rh * 1.06, rh * 1.04), (0, 0.03 * hq, zc + rh * 0.45, rh * 1.08, rh * 1.06),
          (0, 0.015 * hq, zc + rh * 1.04, rh * 0.6, rh * 0.6)], hair, cap0=False)
    if hat is not None:
        if hat[0] == 'sun':
            tube([(0, 0, zc + rh * 0.50, rh * 2.1, rh * 2.1), (0, 0, zc + rh * 0.72, rh * 1.05, rh * 1.05)], hat[1], n=8)
            tube([(0, 0, zc + rh * 0.72, rh * 1.05, rh * 1.05), (0, 0, zc + rh * 1.22, rh * 0.85, rh * 0.85)], hat[1], n=8, cap0=False)
        else:
            tube([(0, 0.01, zc + rh * 0.42, rh * 1.13, rh * 1.13), (0, 0.01, zc + rh * 1.12, rh * 0.8, rh * 0.8)], hat[1], cap0=False)
            limb((0, -rh * 0.9, zc + rh * 0.5), (0, -rh * 1.9, zc + rh * 0.42), rh * 0.55, rh * 0.45, hat[1])
    if kind in ('walk', 'stand', 'photo') and extra is not None:      # 背包
        limb((0, 0.29, hip + 0.10), (0, 0.29, sh - 0.04), 0.14, 0.12, extra)
    if kind == 'parasol':
        tp = (0.09, -0.06, 2.20)
        limb((0.24, -0.20, sh - 0.12), tp, 0.014, 0.014, (0.25, 0.22, 0.2))
        n = 8
        rim = [(tp[0] + 0.58 * math.cos(2 * math.pi * i / n), tp[1] + 0.58 * math.sin(2 * math.pi * i / n), 2.02) for i in range(n)]
        add(rim + [tp], [(i, (i + 1) % n, n) for i in range(n)] + [((i + 1) % n, i, n) for i in range(n)], extra)
    if kind == 'guide':
        limb((0.34, -0.06, sh + 0.44), (0.34, -0.06, 2.62), 0.014, 0.014, (0.25, 0.22, 0.2))
        fl = [(0.34, -0.06, 2.62), (0.34, -0.06, 2.36), (0.72, -0.06, 2.40), (0.72, -0.06, 2.58)]
        add(fl, [(0, 1, 2, 3), (3, 2, 1, 0)], extra)
    me = bpy.data.meshes.new(name)
    me.from_pydata(V, [], F)
    me.materials.append(FIGURE)
    at = me.attributes.new(name="figc", type='FLOAT_VECTOR', domain='POINT')
    at.data.foreach_set("vector", [c for col in C for c in col])
    me.update()
    return me

VARIANTS = {}      # kind -> [(mesh, height, zmin)]
TREE_H = {"tree": 1.5, "willow": 1.4, "pine": 1.7, "bush": 0.42, "ginkgo": 1.5, "maple": 1.4}
PH_DIR = os.path.normpath(os.path.join(HERE, "..", "assets", "polyhaven", "models"))
LIB_TREES = {
    "tree": [("island_tree_01", "island_tree_01_LOD1"), ("island_tree_02", "island_tree_02_LOD1"), ("island_tree_03", "island_tree_03_LOD1")],
    "willow": [("tree_small_02", "tree_small_02_LOD1")],
    "pine": [("fir_sapling_medium", "fir_sapling_medium_a_LOD1"), ("fir_sapling_medium", "fir_sapling_medium_b_LOD1"),
             ("fir_sapling_medium", "fir_sapling_medium_c_LOD1")],
    "bush": [("shrub_01", "shrub_01_a_LOD1"), ("shrub_01", "shrub_01_b_LOD1"), ("shrub_03", "shrub_03_a_LOD1"), ("shrub_03", "shrub_03_b_LOD1")],
    "maple": [("island_tree_02", "island_tree_02_LOD1"), ("island_tree_03", "island_tree_03_LOD1")],
    "ginkgo": [("island_tree_01", "island_tree_01_LOD1"), ("island_tree_02", "island_tree_02_LOD1")],
}
TINTS = {"maple": ((0.74, 0.16, 0.08), 0.78), "ginkgo": ((0.96, 0.72, 0.16), 0.8)}
_LOADED = {}
def load_lib_mesh(file, obname):
    key = (file, obname)
    if key in _LOADED:
        return _LOADED[key]
    path = os.path.join(PH_DIR, file, file + ".blend")
    with bpy.data.libraries.load(path, link=False) as (src, dst):
        dst.objects = [obname]
    ob = dst.objects[0]
    me = ob.data
    zs = [v.co.z for v in me.vertices]
    res = (me, max(zs) - min(zs), min(zs))
    bpy.data.objects.remove(ob)
    _LOADED[key] = res
    return res

def is_leaf_mat(name):
    n = name.lower()
    return ('leaves' in n or 'twigs' in n or 'shrub' in n
            or ('branches' in n and ('island_tree' in n or 'tree_small' in n)))

def tint_leaf_material(mat, tint=None):
    """把素材库叶片材质重建成简单 Principled（贴图 × 明亮绿色，alpha 镂空，逐棵随机色相/明度）。"""
    nt = mat.node_tree
    imgs = [n for n in nt.nodes if n.type == 'TEX_IMAGE' and n.image]
    diff = next((n for n in imgs if 'diff' in n.image.name.lower()), None)
    alpha = next((n for n in imgs if 'alpha' in n.image.name.lower() or 'mask' in n.image.name.lower()), None)
    if diff is None:
        return
    diff.image.colorspace_settings.name = 'sRGB'
    if alpha is not None:
        alpha.image.colorspace_settings.name = 'Non-Color'
    out = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None) \
        or next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL'), None) or nt.nodes.new("ShaderNodeOutputMaterial")
    for l in [l for l in nt.links if l.to_node == out]:
        nt.links.remove(l)
    p = nt.nodes.new("ShaderNodeBsdfPrincipled")
    p.inputs["Roughness"].default_value = 0.8
    if "Specular IOR Level" in p.inputs:
        p.inputs["Specular IOR Level"].default_value = 0.25
    oi = nt.nodes.new("ShaderNodeObjectInfo")
    hs = nt.nodes.new("ShaderNodeHueSaturation")
    nt.links.new(map_range(nt, oi.outputs["Random"], 0.47, 0.53), hs.inputs["Hue"])
    nt.links.new(map_range(nt, oi.outputs["Random"], 0.9, 1.25), hs.inputs["Value"])
    nt.links.new(diff.outputs["Color"], hs.inputs["Color"])
    col = hs.outputs["Color"]
    if tint is not None:
        col = mix_rgb(nt, col, rgb(nt, tint[0]), tint[1], 'MIX')
    elif 'fir' in mat.name or 'twigs' in mat.name:
        col = mix_rgb(nt, col, rgb(nt, (0.26, 0.50, 0.18)), 0.65, 'MIX')
    elif 'tree_small' in mat.name:
        col = mix_rgb(nt, col, rgb(nt, (0.44, 0.62, 0.22)), 0.55, 'MIX')
    else:
        col = mix_rgb(nt, col, rgb(nt, (0.27, 0.54, 0.19)), 0.55, 'MIX')
    nt.links.new(col, p.inputs["Base Color"])
    nt.links.new(alpha.outputs["Color"] if alpha is not None else diff.outputs["Alpha"], p.inputs["Alpha"])
    nt.links.new(p.outputs["BSDF"], out.inputs["Surface"])

def make_variants():
    if WEB:
        for kind, items in LIB_TREES.items():
            VARIANTS[kind] = [(None, 1.0, 0.0)] * len(items)
        return
    for kind, items in LIB_TREES.items():
        lst = []
        for (file, obname) in items:
            me, h, z0 = load_lib_mesh(file, obname)
            if kind in TINTS:
                me = me.copy()
                for i, m in enumerate(me.materials):
                    if m and is_leaf_mat(m.name):
                        m2 = m.copy(); tint_leaf_material(m2, tint=TINTS[kind]); me.materials[i] = m2
            lst.append((me, h, z0))
        VARIANTS[kind] = lst
    done = set()
    for kind, lst in VARIANTS.items():
        for (me, h, z0) in lst:
            for m in me.materials:
                if m and m.name not in done:
                    done.add(m.name)
                    if kind not in TINTS and is_leaf_mat(m.name):
                        tint_leaf_material(m)
    print("[fc] tree library loaded")

N_PLANTS = 0
def plant(kind, x, y, s=1.0, z=None):
    global N_PLANTS
    if z is None:
        z = FLOOR
    if WEB:
        hh = s * TREE_H[kind] * random.uniform(0.9, 1.1)
        PLANTS.append([kind, random.randrange(len(LIB_TREES[kind])), round(x, 2), round(y, 2), round(z, 2), round(hh, 2), round(random.uniform(0, 6.28), 2)])
        N_PLANTS += 1
        return None
    me, h, z0 = random.choice(VARIANTS[kind])
    k = s * TREE_H[kind] / h
    ob = bpy.data.objects.new(kind, me)
    ob.scale = (k * random.uniform(0.9, 1.1), k * random.uniform(0.9, 1.1), k)
    ob.location = (x, y, z - z0 * k)
    ob.rotation_euler = (0, 0, random.uniform(0, 6.28))
    COL.objects.link(ob)
    N_PLANTS += 1
    return ob

def tree_kind(x, y, z0):
    """按位置选树种：景山松柏为主，宫内松柏，城外杨柳/阔叶，秋天点缀银杏与红叶。"""
    r = random.random()
    if z0 > 0.5:
        return "pine" if r < 0.6 else ("ginkgo" if r < 0.72 else "tree")
    if z0 >= FLOOR - 1e-6 and abs(x) < 44 and -60 < y < 52:
        return "pine" if r < 0.65 else ("tree" if r < 0.92 else "ginkgo")
    return "willow" if r < 0.4 else ("tree" if r < 0.8 else ("ginkgo" if r < 0.92 else "maple"))

TREES = []   # (x, y, scale, z0)

def compound(b, cx, cy, w, d, hall_w, hall_d, hall_h, roof_mat=GOLD, z0=FLOOR, side=True, double=False, trees=True):
    wall_ring(b, cx - w / 2, cy - d / 2, cx + w / 2, cy + d / 2, z0=z0)
    hall(b, cx, cy + d * 0.2, hall_w, hall_d, hall_h, plat_h=0.2, plat_pad=0.35, roof_mat=roof_mat, z0=z0, double=double)
    if side:
        hall(b, cx - w / 2 + 0.95, cy - d * 0.1, 0.8, hall_w * 0.5, hall_h * 0.7, plat_h=0.1, plat_pad=0.15,
             roof_mat=roof_mat, stair=False, z0=z0, roof_h=0.45)
        hall(b, cx + w / 2 - 0.95, cy - d * 0.1, 0.8, hall_w * 0.5, hall_h * 0.7, plat_h=0.1, plat_pad=0.15,
             roof_mat=roof_mat, stair=False, z0=z0, roof_h=0.45)
    if trees and random.random() < 0.7:
        TREES.append((cx + random.uniform(-1.2, 1.2), cy - d * 0.3 + random.uniform(-0.3, 0.3), random.uniform(0.6, 0.8), z0))

_COR_N = [0]
def corridor(b, cx, cy, w, d, roof_mat=GOLD, z0=FLOOR, h=0.5):
    # 成排的廊庑首尾相接、屋面在同一个斜面上：相邻两座的高度、进深、台基各差一点，面就不会重合发黑
    k = _COR_N[0]; _COR_N[0] += 1
    h, w, d = h + 0.012 * (k % 3), w + 0.008 * (k % 2), d + 0.008 * (k % 2)
    hall(b, cx, cy, w, d, h, plat_h=0.12 + 0.004 * (k % 4), plat_pad=0.2, roof_h=0.42 * min(w, d) + 0.2, roof_mat=roof_mat,
         stair=False, z0=z0, rail=False)

def gate_tower(b, cx, cy, w, d, h_base, hall_w, hall_d, hall_h, double=True, z0=FLOOR):
    box(b, cx, cy, z0, w, d, 0.2, GREY_TILE)
    box(b, cx, cy, z0 + 0.2, w, d, h_base - 0.2, RED)
    box(b, cx, cy, z0 + h_base, w + 0.2, d + 0.2, 0.14, GREY_TILE)
    box(b, cx, cy, z0, 1.1, d + 0.2, 0.95, RIDGE)
    balustrade(b, [(cx - w / 2 - 0.05, cy - d / 2 - 0.05), (cx + w / 2 + 0.05, cy - d / 2 - 0.05),
                   (cx + w / 2 + 0.05, cy + d / 2 + 0.05), (cx - w / 2 - 0.05, cy + d / 2 + 0.05)], z0 + h_base + 0.14, step=0.9)
    hall(b, cx, cy, hall_w, hall_d, hall_h, double=double, plat_h=0.12, plat_pad=0.3, stair=False,
         z0=z0 + h_base + 0.14, rail=False)

def icosphere(cx, cy, cz, r, sub=2, squash=0.85):
    t = (1 + 5 ** 0.5) / 2
    v = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t),
         (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    f = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2),
         (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2), (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5),
         (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    def norm(p):
        l = math.sqrt(sum(c * c for c in p)); return tuple(c / l for c in p)
    v = [norm(p) for p in v]
    for _ in range(sub):
        cache, nf = {}, []
        def mid(a, b2):
            k = (min(a, b2), max(a, b2))
            if k not in cache:
                v.append(norm(tuple((v[a][i] + v[b2][i]) / 2 for i in range(3)))); cache[k] = len(v) - 1
            return cache[k]
        for a, b2, c in f:
            ab, bc, ca = mid(a, b2), mid(b2, c), mid(c, a)
            nf += [(a, ab, ca), (b2, bc, ab), (c, ca, bc), (ab, bc, ca)]
        f = nf
    out = [(x * r * random.uniform(0.9, 1.08) + cx, y * r * random.uniform(0.9, 1.08) + cy,
            z * r * squash * random.uniform(0.92, 1.08) + cz) for (x, y, z) in v]
    return out, f

def tree_obj(x, y, s=1.0, z0=FLOOR):
    b = B("Tree")
    th = random.uniform(0.35, 0.55) * s
    prism(b, x, y, z0, 0.07 * s, th + 0.45 * s, TRUNK, n=6)
    # 主冠 + 若干小叶团，平滑着色后呈柔和的树冠轮廓
    R = random.uniform(0.48, 0.62) * s
    v, f = icosphere(x, y, z0 + th + 0.5 * s, R * 0.85, sub=2, squash=0.8)
    b.add(v, f, LEAF)
    n = random.choice([7, 8, 10])
    for i in range(n):
        a = random.uniform(0, 2 * math.pi)
        rr = random.uniform(0.2, 0.55) * s
        r = random.uniform(0.2, 0.34) * s
        v, f = icosphere(x + rr * math.cos(a), y + rr * math.sin(a), z0 + th + random.uniform(0.2, 0.75) * s + r * 0.5, r, sub=2)
        b.add(v, f, LEAF)
    return b.build(smooth=True)

def bush(b, x, y, s=0.5, z0=FLOOR):
    plant("bush", x, y, s * 2.4, z=z0)

def tree_patch(x0, y0, x1, y1, n, s=(0.8, 1.2), z0=FLOOR):
    for _ in range(n):
        TREES.append((random.uniform(x0, x1), random.uniform(y0, y1), random.uniform(*s), z0))

# ----------------------------------------------------------------------------- 尺寸
WX, WS, WN = 37.5, -48.0, 48.0
MOAT_IN = (-39.5, -57.5, 39.5, 49.8)     # 筒子河内沿
MOAT_OUT = (-43.0, -61.0, 43.0, 53.3)    # 筒子河外沿
ISL = (-48.0, -66.0, 48.0, 82.0)         # 岛屿顶面范围（含城外绿地与景山）
HILL_C = (0.0, 67.0)                      # 景山中心

def hill_z(x, y):
    """景山高度场：五峰一字排开。"""
    hx, hy = x - HILL_C[0], y - HILL_C[1]
    z = 0.0
    for (px, H, rx, ry) in ((0, 7.5, 9.0, 8.5), (-6.0, 5.2, 7.0, 7.0), (6.0, 5.2, 7.0, 7.0), (-12.0, 3.4, 6.0, 6.0), (12.0, 3.4, 6.0, 6.0)):
        r2 = ((hx - px) / rx) ** 2 + (hy / ry) ** 2
        if r2 < 1:
            z = max(z, H * (1 - r2) ** 1.1)
    return z

# ----------------------------------------------------------------------------- 地形岛屿（厚重的岩层切面）
def island():
    b = B("Island")
    x0, y0, x1, y1 = ISL
    cx, cy, hw, hd = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    N = 180
    ph = [random.uniform(0, 6.28) for _ in range(5)]
    def profile(a):
        return (0.5 * math.sin(3 * a + ph[0]) + 0.3 * math.sin(7 * a + ph[1]) + 0.22 * math.sin(13 * a + ph[2])
                + 0.14 * math.sin(23 * a + ph[3]) + 0.1 * math.sin(41 * a + ph[4]))
    def base_xy(a):
        c, s = math.cos(a), math.sin(a)
        e = 0.18
        return math.copysign(abs(c) ** e, c) * hw, math.copysign(abs(s) ** e, s) * hd
    def ring(scale, z, amp, jitter, zj):
        pts = []
        for i in range(N):
            a = 2 * math.pi * i / N
            x, y = base_xy(a)
            w = scale * (1 + amp * profile(a)) + random.uniform(-jitter, jitter)
            pts.append((cx + x * w, cy + y * w, z + random.uniform(-zj, zj)))
        return pts
    top = []
    for i in range(N):
        a = 2 * math.pi * i / N
        x, y = base_xy(a)
        w = 1.0 + 0.02 * (profile(a) + 1.3)
        top.append((cx + x * w, cy + y * w, 0.0))
    rings = [top,
             ring(1.0, -2.2, 0.03, 0.012, 0.4), ring(0.995, -5.5, 0.05, 0.02, 0.7), ring(0.985, -9.5, 0.065, 0.025, 0.8),
             ring(0.965, -13.5, 0.075, 0.03, 0.8), ring(0.93, -17.5, 0.085, 0.03, 0.8), ring(0.87, -21.0, 0.095, 0.03, 0.8),
             ring(0.76, -24.0, 0.1, 0.03, 0.6), ring(0.55, -26.5, 0.1, 0.03, 0.4), ring(0.3, -28.0, 0.1, 0.02, 0.3)]
    v, f = [], []
    for r in rings:
        v.extend(r)
    R = len(rings)
    for k in range(R - 1):
        for i in range(N):
            j = (i + 1) % N
            f.append((k * N + i, k * N + j, (k + 1) * N + j, (k + 1) * N + i))
    v.append((cx, cy, -29.0)); apex = len(v) - 1
    for i in range(N):
        j = (i + 1) % N
        f.append(((R - 1) * N + j, (R - 1) * N + i, apex))
    b.add(v, f, EARTH)
    b.add(list(top), [tuple(reversed(range(N)))], GRASS)
    return b.build()

def jingshan():
    """景山：五峰土山 + 五亭 + 树木。"""
    b = B("Jingshan")
    X0, X1, Y0, Y1 = -19.0, 19.0, HILL_C[1] - 9.5, HILL_C[1] + 9.5
    nx, ny = 76, 38
    verts = []
    for j in range(ny + 1):
        for i in range(nx + 1):
            x = X0 + (X1 - X0) * i / nx
            y = Y0 + (Y1 - Y0) * j / ny
            z = hill_z(x, y)
            if z > 0.05:
                z += random.uniform(-0.12, 0.12) + 0.2 * math.sin(x * 1.7) * math.sin(y * 2.3) * min(1, z)
            verts.append((x, y, max(z, 0.0) + 0.14))
    faces = []
    for j in range(ny):
        for i in range(nx):
            a = j * (nx + 1) + i
            faces.append((a, a + 1, a + nx + 2, a + nx + 1))
    hb = B("JingshanHill")
    hb.add(verts, faces, GRASS)
    hb.build(smooth=True)
    box(b, (X0 + X1) / 2, (Y0 + Y1) / 2, 0.0, X1 - X0 + 3.4, Y1 - Y0 + 2.8, 0.06, STONE)
    # 山脚围墙 + 南门
    wall_ring(b, X0 - 1.5, Y0 - 1.2, X1 + 1.5, Y1 + 1.2, h=0.6, z0=0.0, gate=True)
    # 五亭
    peaks = ((0, 7.5), (-6.0, 5.2), (6.0, 5.2), (-12.0, 3.4), (12.0, 3.4))
    for k, (px, H) in enumerate(peaks):
        zt = hill_z(HILL_C[0] + px, HILL_C[1])
        zt += 0.14
        box(b, HILL_C[0] + px, HILL_C[1], zt - 0.3, 2.6, 2.6, 0.45, MARBLE)
        if k == 0:
            pavilion(b, HILL_C[0] + px, HILL_C[1], 1.6, 1.0, z0=zt + 0.15, plat_h=0.0)
        else:
            pavilion(b, HILL_C[0] + px, HILL_C[1], 1.2, 0.8, z0=zt + 0.15, plat_h=0.0, double=(k < 3))
    # 山脚寿皇殿（北）与绮望楼（南）
    hall(b, 0, Y1 - 2.0, 3.0, 1.5, 0.95, plat_h=0.25, plat_pad=0.35, roof_h=0.9, z0=0.0)
    hall(b, 0, Y0 + 2.2, 2.6, 1.2, 0.8, plat_h=0.2, plat_pad=0.3, roof_h=0.75, z0=0.0)
    b.build()
    n = 0
    while n < 240:
        x, y = random.uniform(X0, X1), random.uniform(Y0, Y1)
        z = hill_z(x, y)
        if z < 0.05 and random.random() < 0.6:
            continue
        if any(abs(x - (HILL_C[0] + px)) < 1.8 and abs(y - HILL_C[1]) < 1.8 for (px, H) in peaks):
            continue
        TREES.append((x, y, random.uniform(0.7, 1.1), z + 0.1))
        n += 1

def ground():
    b = B("Ground")
    x0, y0, x1, y1 = MOAT_IN
    box(b, (x0 + x1) / 2, (y0 + y1) / 2, 0.0, x1 - x0, y1 - y0, FLOOR, STONE)       # 城内石板台地
    X0, Y0, X1, Y1 = MOAT_OUT
    box(b, (X0 + X1) / 2, (Y0 + Y1) / 2, 0.0, X1 - X0, Y1 - Y0, 0.05, MOAT_BED)    # 筒子河河床（水面见 water()）
    # 河外石岸
    for (a, bb, c, d) in [(X0 - 1.0, Y0 - 1.0, X1 + 1.0, Y0), (X0 - 1.0, Y1, X1 + 1.0, Y1 + 1.0),
                          (X0 - 1.0, Y0, X0, Y1), (X1, Y0, X1 + 1.0, Y1)]:
        box(b, (a + c) / 2, (bb + d) / 2, 0.0, c - a, d - bb, 0.26, STONE)
    for (a, bb, c, d) in [(x0 - 0.3, y0 - 0.3, x1 + 0.3, y0), (x0 - 0.3, y1, x1 + 0.3, y1 + 0.3),
                          (x0 - 0.3, y0, x0, y1), (x1, y0, x1 + 0.3, y1)]:
        box(b, (a + c) / 2, (bb + d) / 2, 0.0, c - a, d - bb, 0.34, MARBLE)
    # 南面御桥 + 御道
    box(b, 0, (Y0 + y0) / 2, 0.0, 3.6, y0 - Y0 + 1.2, 0.36, MARBLE)
    balustrade(b, [(-1.8, Y0 - 0.5), (-1.8, y0 + 0.5)], 0.36, step=0.5, closed=False)
    balustrade(b, [(1.8, Y0 - 0.5), (1.8, y0 + 0.5)], 0.36, step=0.5, closed=False)
    box(b, 0, (Y0 - 1.0 + ISL[1] + 1.5) / 2, 0.0, 16.0, Y0 - 1.0 - ISL[1] - 1.5, 0.26, STONE)   # 桥南广场
    box(b, 0, (Y0 - 1.0 + ISL[1] + 1.5) / 2, 0.26, 2.4, Y0 - 1.0 - ISL[1] - 1.5, 0.02, MARBLE)
    box(b, 0, (WS + y0) / 2, FLOOR, 2.6, WS - y0, 0.02, MARBLE)                     # 午门前御道
    box(b, 0, -14.0, FLOOR, 2.4, 66.0, 0.02, MARBLE)                                 # 城内中轴御路
    # 北面御桥到景山
    box(b, 0, (Y1 + y1) / 2, 0.0, 3.0, Y1 - y1 + 1.2, 0.36, MARBLE)
    box(b, 0, (Y1 + 1.0 + HILL_C[1] - 11.0) / 2, 0.0, 2.2, HILL_C[1] - 11.0 - Y1 - 1.0, 0.08, STONE)
    # 东西环路
    for (cx, cy, w, d) in ((X1 + 2.6, 0, 1.2, Y1 - Y0 + 6), (X0 - 2.6, 0, 1.2, Y1 - Y0 + 6)):
        box(b, cx, cy, 0.0, w, d, 0.06, DIRT)
    # 东华门、西华门外的石桥（原来两座城门对着河，没有桥）
    for sx in (-1, 1):
        ba, bb = x1 - 0.3, X1 + 0.8
        box(b, sx * (ba + bb) / 2, -32.0, 0.0, bb - ba, 2.6, 0.36, MARBLE)
        for yy in (-33.3, -30.7):
            balustrade(b, [(min(sx * ba, sx * bb), yy), (max(sx * ba, sx * bb), yy)], 0.36, step=0.5, closed=False)
    return b.build()

def smooth01(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)

def gold_river_y(x):
    """内金水河的中线（弓形）。"""
    return -35.5 - 3.0 * math.cos(math.pi * x / 30)

def water():
    """筒子河和内金水河的水面。顶点属性 shore：R = 近岸程度，G = 水深程度（材质和网页版水面都用它）。"""
    w = B("Water")
    x0, y0, x1, y1 = MOAT_IN
    X0, Y0, X1, Y1 = MOAT_OUT
    ZW = 0.14
    verts, sh, faces = [], [], []
    def bank_d(x, y):
        do = min(x - X0, X1 - x, y - Y0, Y1 - y)          # 到外岸
        di = max(x0 - x, x - x1, y0 - y, y - y1)          # 到内岸
        return max(0.0, min(do, di))
    def strip(ax, ay, bx, by):
        nx, ny = max(1, int(round((bx - ax) / 0.5))), max(1, int(round((by - ay) / 0.5)))
        base = len(verts)
        for j in range(ny + 1):
            for i in range(nx + 1):
                x, y = ax + (bx - ax) * i / nx, ay + (by - ay) * j / ny
                d = bank_d(x, y)
                verts.append((x, y, ZW))
                sh.append((1.0 - smooth01(d / 0.55), smooth01(d / 1.6)))
        for j in range(ny):
            for i in range(nx):
                a = base + j * (nx + 1) + i
                faces.append((a, a + 1, a + nx + 2, a + nx + 1))
    strip(X0, Y0, X1, y0); strip(X0, y1, X1, Y1); strip(X0, y0, x0, y1); strip(x1, y0, X1, y1)
    # 内金水河：河窄水浅，三排顶点
    M = 48
    rverts, rsh, rfaces = [], [], []
    for i in range(M + 1):
        x = -15 + 30 * i / M
        yc = gold_river_y(x)
        for (dy, s_, d_) in ((-1.1, 1.0, 0.0), (0.0, 0.1, 0.65), (1.1, 1.0, 0.0)):
            rverts.append((x, yc + dy, FLOOR + 0.08))
            rsh.append((s_, d_))
    for i in range(M):
        a = 3 * i
        rfaces.append((a, a + 3, a + 4, a + 1)); rfaces.append((a + 1, a + 4, a + 5, a + 2))
    if WEB:
        # 网页版的水面是一个平面镜，只能有一个水位：内金水河比筒子河高，单独导出成普通的光滑材质（靠环境反射）
        rb = B("GoldRiver")
        rb.add(rverts, rfaces, RIVER_WEB)
        rb.build()
    else:
        base = len(verts)
        verts.extend(rverts); sh.extend(rsh)
        faces.extend(tuple(i + base for i in f) for f in rfaces)
    w.add(verts, faces, WATER)
    ob = w.build()
    attr = ob.data.attributes.new(name="shore", type='FLOAT_COLOR', domain='POINT')
    for k, (s_, d_) in enumerate(sh):
        attr.data[k].color = (s_, d_, 0.0, 1.0)
    try:
        ob.data.attributes.active_color = attr
    except Exception:
        pass
    print(f"[fc] water faces={len(faces)}")

def court_life():
    """广场和台基上的陈设与游人。空荡荡的石板地看不出尺度；人和铜缸给出比例，也让中轴线有了人气。
    用自己的随机数，不影响树木的位置。小人是沙盘人偶（figure_mesh）：有头、身子、胳膊和腿，站、走、拍照、
    孩子、长裙、打伞、举小旗的导游几种，一共四十来个样子，每个人从里面挑一个，同一个样子的人共用一份网格。
    比真实比例大一倍多（建筑本身也放大了 1.8 倍）。原来是一段身子一个头的两截棱柱，拉近了是一地彩色的小木桩。"""
    R = random.Random(2101)
    R2 = random.Random(2103)                 # 人偶的样子和朝向另用一个随机数：R 的取数次序不变，人还站在原来的位置
    b = B("CourtLife")
    ZT, ZH = FLOOR + 3 * 0.45, FLOOR + 0.5
    n_people = [0]
    BOTTOMS = [(0.12, 0.19, 0.36), (0.07, 0.07, 0.08), (0.46, 0.41, 0.31), (0.34, 0.35, 0.37), (0.74, 0.72, 0.66), (0.14, 0.22, 0.42)]
    HAIRS = [(0.03, 0.027, 0.025)] * 5 + [(0.16, 0.09, 0.05), (0.55, 0.54, 0.52)]
    HATS = [('sun', (0.80, 0.72, 0.50)), ('sun', (0.90, 0.88, 0.84)), ('cap', (0.70, 0.12, 0.10)), ('cap', (0.12, 0.20, 0.40)),
            ('cap', (0.88, 0.86, 0.82))]
    BRIGHT = [(0.80, 0.16, 0.14), (0.92, 0.80, 0.30), (0.20, 0.42, 0.62), (0.90, 0.88, 0.84), (0.84, 0.45, 0.55)]
    KINDS = ['stand'] * 11 + ['walk'] * 13 + ['photo'] * 3 + ['child'] * 4 + ['dress'] * 5 + ['parasol'] * 3 + ['guide']
    POOL = []
    for i, kd in enumerate(KINDS):
        hat = R2.choice(HATS) if (kd not in ('parasol',) and R2.random() < 0.32) else None
        if kd == 'parasol':
            ex = R2.choice(BRIGHT)
        elif kd == 'guide':
            ex = (0.92, 0.78, 0.16)
        else:
            ex = R2.choice(BOTTOMS + BRIGHT[:3]) if R2.random() < 0.4 else None
        POOL.append(figure_mesh(f"Fig{i:02d}", kd, R2.choice(CROWD_RGB), R2.choice(BOTTOMS), R2.choice(HAIRS), hat, ex, R2))
    gh = [0.0]                               # 这一群人大致朝哪边
    def person(x, y, z):
        k = R.uniform(0.88, 1.12)
        R.randrange(len(CROWD_RGB))          # 这三次取数是原来挑衣服和帽子颜色用的，留着是为了后面的人不挪位置
        if R.random() < 0.32:
            R.randrange(len(CROWD_RGB))
        me = POOL[R2.randrange(len(POOL))]
        s, rot = 0.235 * k, gh[0] + R2.gauss(0.0, 0.4)
        if WEB:
            name = "Lib_" + me.name
            if name not in FIG_INST:
                FIG_INST[name] = []
                COL.objects.link(bpy.data.objects.new(name, me))
            FIG_INST[name].append([x, y, z, s, s, s, 0.0, 0.0, rot])
        else:
            ob = bpy.data.objects.new("Fig", me)
            ob.location, ob.scale, ob.rotation_euler = (x, y, z), (s, s, s), (0.0, 0.0, rot)
            COL.objects.link(ob)
        n_people[0] += 1
    def vat(x, y, z, k=1.0):
        box(b, x, y, z, 0.34 * k, 0.34 * k, 0.06 * k, MARBLE)
        prism(b, x, y, z + 0.06 * k, 0.17 * k, 0.20 * k, BRONZE, n=10)
    def lion(x, y, z):
        box(b, x, y, z, 0.46, 0.60, 0.28, MARBLE)
        box(b, x, y + 0.03, z + 0.28, 0.28, 0.38, 0.24, BRONZE)
        prism(b, x, y - 0.13, z + 0.44, 0.12, 0.18, BRONZE, n=8)
    def burner(x, y, z):
        prism(b, x, y, z, 0.15, 0.10, MARBLE, n=8)
        prism(b, x, y, z + 0.10, 0.11, 0.22, BRONZE, n=8)
        prism(b, x, y, z + 0.32, 0.17, 0.045, BRONZE, n=8)
        prism(b, x, y, z + 0.365, 0.075, 0.15, BRONZE, n=8)
    def crowd(x0, y0, x1, y1, z, groups, rects=(), size=(2, 7), spread=0.45, axis=0.0, ok=None):
        for _ in range(groups):
            gx = max(x0, min(x1, R.gauss(0.0, axis))) if axis > 0 else R.uniform(x0, x1)   # axis > 0：往中轴线上聚
            gy = R.uniform(y0, y1)
            # 一群人大致朝一个方向：七成沿中轴线朝南或朝北（脸朝 −y 是南），其余随意
            gh[0] = (R2.choice((0.0, math.pi)) + R2.gauss(0.0, 0.45)) if R2.random() < 0.7 else R2.uniform(0.0, 2 * math.pi)
            for _ in range(R.randint(*size)):
                x, y = gx + R.gauss(0, spread), gy + R.gauss(0, spread)
                if not (x0 <= x <= x1 and y0 <= y <= y1):
                    continue
                if any(a <= x <= c and bb <= y <= d for (a, bb, c, d) in rects):
                    continue
                if ok is not None and not ok(x, y):
                    continue
                person(x, y, z(x, y) if callable(z) else z)
    # 午门外：桥南广场、御桥、午门前
    crowd(-7.0, -65.3, 7.0, -62.3, 0.28, 9, axis=3.0)
    crowd(-1.5, -61.2, 1.5, -57.6, 0.36, 4, spread=0.3)
    crowd(-4.1, -57.0, 4.1, -50.6, FLOOR + 0.02, 10, axis=1.8)
    # 太和门广场：内金水河两岸，过桥的人走在桥上
    BRIDGES = (-7.5, -3.75, 0.0, 3.75, 7.5)
    def on_bridge(x):
        return any(abs(x - bx) < (0.5 if bx == 0 else 0.34) for bx in BRIDGES)
    def sq_ok(x, y):
        return abs(y - gold_river_y(x)) > 1.75 or on_bridge(x)
    def sq_z(x, y):
        dy = abs(y - gold_river_y(x))
        return FLOOR + (0.48 if dy < 0.6 else 0.40) if dy <= 1.75 else FLOOR + 0.02
    crowd(-15.0, -46.4, 15.0, -32.9, sq_z, 30, axis=5.0, ok=sq_ok)
    # 太和殿广场
    crowd(-17.0, -26.4, 17.0, -14.9, FLOOR + 0.02, 38, axis=6.5, rects=[(-2.2, -15.6, 2.2, -14.0)])
    # 三台之上：太和殿前后、中和殿、保和殿四周
    crowd(-12.8, -12.4, 12.8, -0.2, ZT, 14, rects=[(-6.3, -10.5, 6.3, -2.5)])
    crowd(-7.8, 0.0, 7.8, 7.4, ZT, 5, rects=[(-2.7, 1.1, 2.7, 6.5)])
    crowd(-12.3, 7.6, 12.3, 15.9, ZT, 8, rects=[(-5.0, 8.5, 5.0, 14.9)])
    # 后三宫台基
    crowd(-5.3, 19.7, 5.3, 36.3, ZH, 9, spread=0.35,
          rects=[(-4.3, 20.9, 4.3, 26.1), (-2.0, 26.5, 2.0, 30.5), (-4.3, 30.7, 4.3, 35.7), (-5.5, 22.2, -3.0, 24.8), (3.0, 22.2, 5.5, 24.8)])
    # 御花园
    crowd(-13.0, 39.6, 13.0, 46.4, FLOOR, 11, spread=0.4,
          rects=[(-3.6, 39.9, 3.6, 45.8), (-10.2, 39.8, -6.8, 43.2), (6.8, 39.8, 10.2, 43.2), (7.8, 43.2, 14.0, 47.0), (-14.0, 43.4, -10.0, 46.2)])
    # 神武门外到景山，东西两侧的环路
    crowd(-1.2, 50.2, 1.2, 56.0, lambda x, y: 0.36 if y < 53.6 else 0.08, 4, spread=0.3)
    for sx in (-1, 1):
        crowd(sx * 45.6 - 0.45, -55.0, sx * 45.6 + 0.45, 50.0, 0.06, 9, size=(1, 3), spread=0.3)
        crowd(sx * 41.3 - 1.6, -32.9, sx * 41.3 + 1.6, -31.1, 0.36, 2, size=(1, 3), spread=0.3)
    # 陈设：太和门前的铜狮，太和殿前的铜鼎，台基脚下和殿侧的铜缸
    for sx in (-1, 1):
        lion(sx * 3.5, -33.2, FLOOR)
        for x in (2.7, 4.1, 5.5):
            burner(sx * x, -11.5, ZT)
        for x in (4.0, 6.6, 9.2, 11.8):
            vat(sx * x, -14.6, FLOOR)
        for y in (-8.6, -4.4):
            vat(sx * 7.6, y, ZT)
        vat(sx * 5.8, 10.2, ZT); vat(sx * 5.8, 13.2, ZT)
        vat(sx * 2.9, 20.2, ZH, 0.85); vat(sx * 4.8, 28.5, ZH, 0.85)
        for y in (-22.0, -17.5):
            vat(sx * 16.4, y, FLOOR)
    b.build()
    print(f"[fc] court life: people={n_people[0]}")

# ----------------------------------------------------------------------------- 城墙 / 城门 / 角楼
def city_wall():
    b = B("CityWall")
    H, T = 1.15, 1.0
    for (x0, y0, x1, y1) in [(-WX, WS, WX, WS), (-WX, WN, WX, WN), (-WX, WS, -WX, WN), (WX, WS, WX, WN)]:
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        w = abs(x1 - x0) + T if x0 != x1 else T
        d = abs(y1 - y0) + T if y0 != y1 else T
        box(b, cx, cy, FLOOR, w + 0.3, d + 0.3, 0.18, GREY_TILE)
        box(b, cx, cy, FLOOR + 0.18, w, d, H - 0.18, RED)
        box(b, cx, cy, FLOOR + H, w + 0.2, d + 0.2, 0.08, GREY_TILE)
        if x0 != x1:
            for xx in range(int(x0) + 1, int(x1), 2):
                box(b, xx, cy + 0.45, FLOOR + H + 0.08, 1.0, 0.16, 0.24, GREY_TILE)
                box(b, xx, cy - 0.45, FLOOR + H + 0.08, 1.0, 0.16, 0.24, GREY_TILE)
        else:
            for yy in range(int(y0) + 1, int(y1), 2):
                box(b, cx + 0.45, yy, FLOOR + H + 0.08, 0.16, 1.0, 0.24, GREY_TILE)
                box(b, cx - 0.45, yy, FLOOR + H + 0.08, 0.16, 1.0, 0.24, GREY_TILE)
    for sx in (-1, 1):
        for sy in (-1, 1):
            cx, cy = sx * WX, (WS if sy < 0 else WN)
            z = FLOOR + H + 0.08
            box(b, cx, cy, FLOOR, 3.2, 3.2, H + 0.08, RED)
            box(b, cx, cy, z, 3.5, 3.5, 0.12, MARBLE)
            z += 0.12
            balustrade(b, [(cx - 1.7, cy - 1.7), (cx + 1.7, cy - 1.7), (cx + 1.7, cy + 1.7), (cx - 1.7, cy + 1.7)], z, step=0.6)
            box(b, cx, cy, z, 2.4, 2.4, 0.7, BODY)
            for i in range(5):
                for (px, py) in ((cx - 1.2 + 0.6 * i, cy - 1.2), (cx - 1.2 + 0.6 * i, cy + 1.2),
                                 (cx - 1.2, cy - 1.2 + 0.6 * i), (cx + 1.2, cy - 1.2 + 0.6 * i)):
                    prism(b, px, py, z, 0.07, 0.7, COLUMN)
            box(b, cx, cy, z + 0.55, 2.55, 2.55, 0.15, EAVE)
            skirt_roof(b, cx, cy, z + 0.75, 3.7, 3.7, inset=0.95, rise=0.4)
            z += 1.15
            box(b, cx, cy, z - 0.05, 1.7, 1.7, 0.65, BODY)
            box(b, cx, cy, z + 0.45, 1.85, 1.85, 0.15, EAVE)
            skirt_roof(b, cx, cy, z + 0.65, 2.9, 2.9, inset=0.85, rise=0.35)
            z += 1.0
            box(b, cx, cy, z - 0.05, 1.1, 1.1, 0.55, BODY)
            box(b, cx, cy, z + 0.35, 1.25, 1.25, 0.15, EAVE)
            hip_roof(b, cx, cy, z + 0.5, 2.4, 1.4, 0.9, ridge=0.3, ridge_beam=False)
            hip_roof(b, cx, cy, z + 0.5, 1.4, 2.4, 0.9, ridge=0.3, ridge_beam=False)
            box(b, cx, cy, z + 1.3, 0.3, 0.3, 0.25, RIDGE)
            prism(b, cx, cy, z + 1.5, 0.12, 0.45, FINIAL)
    b.build()

    g = B("Meridian")
    gate_tower(g, 0, WS - 0.6, 13.0, 3.0, 1.5, 7.2, 2.0, 1.4, double=True)
    for sx in (-1, 1):
        box(g, sx * 5.6, WS - 4.6, FLOOR, 2.4, 8.0, 0.2, GREY_TILE)
        box(g, sx * 5.6, WS - 4.6, FLOOR + 0.2, 2.4, 8.0, 1.3, RED)
        box(g, sx * 5.6, WS - 4.6, FLOOR + 1.5, 2.6, 8.2, 0.144, GREY_TILE)     # 比城台的顶高 4 毫米，两个顶面不重合
        corridor(g, sx * 5.6, WS - 4.4, 0.8, 2.8, z0=FLOOR + 1.64, h=0.4)
        pavilion(g, sx * 5.6, WS - 7.9, 1.5, 0.8, z0=FLOOR + 1.64, plat_h=0.1)
        pavilion(g, sx * 5.6, WS - 1.3, 1.5, 0.8, z0=FLOOR + 1.64, plat_h=0.1)
    g.build()
    g = B("Gates")
    gate_tower(g, 0, WN + 0.2, 8.5, 2.8, 1.45, 5.2, 1.9, 1.3)
    gate_tower(g, WX + 0.2, -32.0, 2.8, 6.5, 1.45, 1.8, 4.2, 1.2)
    gate_tower(g, -WX - 0.2, -32.0, 2.8, 6.5, 1.45, 1.8, 4.2, 1.2)
    g.build()

# ----------------------------------------------------------------------------- 中轴线
def central_axis():
    b = B("Axis")
    rv, rf, bv, bf = [], [], [], []
    M = 48
    def yc_of(x):
        return -35.5 - 3.0 * math.cos(math.pi * x / 30)
    for i in range(M + 1):
        x = -15 + 30 * i / M
        yc = yc_of(x)
        hw = 1.1
        rv += [(x, yc - hw, FLOOR + 0.03), (x, yc + hw, FLOOR + 0.03)]
        bv += [(x, yc - hw, FLOOR + 0.16), (x, yc + hw, FLOOR + 0.16)]
        bv += [(x, yc - hw - 0.14, FLOOR + 0.16), (x, yc + hw + 0.14, FLOOR + 0.16)]
        bv += [(x, yc - hw - 0.14, FLOOR), (x, yc + hw + 0.14, FLOOR)]
        bv += [(x, yc - hw, FLOOR), (x, yc + hw, FLOOR)]
    for i in range(M):
        rf.append((2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1))
        k = 8 * i
        bf.append((k, k + 8, k + 10, k + 2)); bf.append((k + 1, k + 3, k + 11, k + 9))
        bf.append((k + 2, k + 10, k + 12, k + 4)); bf.append((k + 3, k + 5, k + 13, k + 11))
        bf.append((k, k + 6, k + 14, k + 8)); bf.append((k + 1, k + 9, k + 15, k + 7))
    b.add(bv, bf, MARBLE)
    b.add(rv, rf, MOAT_BED)      # 河床；水面在 water() 里
    for x in (-7.5, -3.75, 0, 3.75, 7.5):
        yc = yc_of(x)
        wid = 1.3 if x == 0 else 0.95
        box(b, x, yc, FLOOR, wid, 3.4, 0.4, MARBLE)
        box(b, x, yc, FLOOR + 0.4, wid, 1.2, 0.08, MARBLE)
        balustrade(b, [(x - wid / 2, yc - 1.7), (x - wid / 2, yc + 1.7)], FLOOR + 0.4, step=0.45, closed=False)
        balustrade(b, [(x + wid / 2, yc - 1.7), (x + wid / 2, yc + 1.7)], FLOOR + 0.4, step=0.45, closed=False)
    hall(b, 0, -29.5, 6.0, 2.3, 1.25, plat_h=0.6, plat_pad=0.75, roof_h=1.35)
    hall(b, -10.5, -29.5, 2.2, 1.3, 0.8, plat_h=0.3, plat_pad=0.4, roof_h=0.8)
    hall(b, 10.5, -29.5, 2.2, 1.3, 0.8, plat_h=0.3, plat_pad=0.4, roof_h=0.8)
    for sx in (-1, 1):
        corridor(b, sx * 18.5, -38.5, 1.3, 15.0)
        hall(b, sx * 18.5, -38.5, 1.5, 2.6, 0.9, plat_h=0.3, plat_pad=0.3, stair=False, roof_h=0.9)
        wall(b, sx * 18.5, -46.6, sx * 18.5, -45.3)
        wall(b, sx * 8.0, -29.5, sx * 18.5, -29.5)
    blocks = [(-13, -12.5, 13, 0.0), (-8.0, 0.0, 8.0, 7.5), (-12.5, 7.5, 12.5, 16.0)]
    TH = 0.45
    for tier in range(3):
        pad = 1.3 - 0.55 * tier
        z = FLOOR + TH * tier
        for (x0, y0, x1, y1) in blocks:
            # 三块台面首尾相接、互不相叠（原来前后两块各往中间多伸出一截，顶面重合，渲染出一道黑线）
            ya, yb = y0 - (pad if y0 == -12.5 else 0.0), y1 + (pad if y1 == 16.0 else 0.0)
            box(b, (x0 + x1) / 2, (ya + yb) / 2, z, (x1 - x0) + 2 * pad, yb - ya, TH, MARBLE)
        p = pad + 0.02
        outline = [(-13 - p, -12.5 - p), (13 + p, -12.5 - p), (13 + p, 0), (8 + p, 0), (8 + p, 7.5), (12.5 + p, 7.5),
                   (12.5 + p, 16 + p), (-12.5 - p, 16 + p), (-12.5 - p, 7.5), (-8 - p, 7.5), (-8 - p, 0), (-13 - p, 0)]
        balustrade(b, outline, z + TH, step=0.7,
                   skip=lambda x, y, p=p: abs(x) < 2.0 and (abs(y - (-12.5 - p)) < 0.05 or abs(y - (16 + p)) < 0.05))
        stairs(b, 0, -12.5 - pad, z, 3.8, TH, steps=5, dir=-1)
        stairs(b, 0, 16.0 + pad, z, 3.0, TH, steps=5, dir=1)
    ZT = FLOOR + 3 * TH
    hall(b, 0, -6.5, 6.4, 3.7, 1.7, double=True, plat_h=0.35, plat_pad=0.6, roof_h=1.65, z0=ZT)
    hall(b, 0, 3.8, 2.6, 2.6, 1.1, plat_h=0.2, plat_pad=0.3, pyramid=True, roof_h=1.3, z0=ZT, stair=False)
    hall(b, 0, 11.7, 5.0, 2.9, 1.5, double=True, plat_h=0.35, plat_pad=0.5, roof_h=1.4, z0=ZT)
    for sx in (-1, 1):
        hall(b, sx * 19.5, -7.5, 1.8, 4.4, 1.25, double=True, plat_h=0.35, plat_pad=0.35, stair=False, roof_h=1.0)
        corridor(b, sx * 21.0, -20.0, 1.3, 17.0)
        corridor(b, sx * 21.0, 7.0, 1.3, 18.0)
        hall(b, sx * 21.0, -27.5, 1.6, 1.8, 0.8, plat_h=0.2, plat_pad=0.3, stair=False, roof_h=0.8)
        hall(b, sx * 9.5, 18.3, 1.8, 1.3, 0.8, plat_h=0.25, plat_pad=0.3, roof_h=0.8)
        corridor(b, sx * 15.0, 18.3, 8.0, 1.1)
    hall(b, 0, 18.3, 3.4, 1.5, 1.0, plat_h=0.45, plat_pad=0.5, roof_h=1.0)
    box(b, 0, 28.0, FLOOR, 11.0, 17.0, 0.5, MARBLE)
    box(b, 0, 19.0, FLOOR, 4.6, 1.0, 0.5, MARBLE)       # 南北两头伸出的月台（分成两块，不和主台面相叠）
    box(b, 0, 37.0, FLOOR, 4.6, 1.0, 0.5, MARBLE)
    balustrade(b, [(-5.5, 19.5), (-2.3, 19.5), (-2.3, 18.5), (2.3, 18.5), (2.3, 19.5), (5.5, 19.5), (5.5, 36.5), (2.3, 36.5),
                   (2.3, 37.5), (-2.3, 37.5), (-2.3, 36.5), (-5.5, 36.5)], FLOOR + 0.5, step=0.7,
               skip=lambda x, y: abs(x) < 1.0 and (abs(y - 18.5) < 0.05 or abs(y - 37.5) < 0.05))
    stairs(b, 0, 18.5, FLOOR, 2.4, 0.5, steps=4, dir=-1)
    ZH = FLOOR + 0.5
    hall(b, 0, 23.5, 4.4, 2.5, 1.3, double=True, plat_h=0.2, plat_pad=0.4, roof_h=1.25, z0=ZH)
    hall(b, 0, 28.5, 1.9, 1.9, 0.85, plat_h=0.1, plat_pad=0.25, pyramid=True, roof_h=1.0, z0=ZH, stair=False)
    hall(b, 0, 33.2, 4.4, 2.3, 1.25, double=True, plat_h=0.2, plat_pad=0.4, roof_h=1.2, z0=ZH)
    for sx in (-1, 1):
        corridor(b, sx * 9.0, 28.0, 1.1, 17.0)
        hall(b, sx * 4.3, 23.5, 1.2, 1.1, 0.65, plat_h=0.1, plat_pad=0.2, stair=False, roof_h=0.55, z0=ZH)
    wall(b, -9.0, 37.8, 9.0, 37.8)
    hall(b, 0, 37.8, 2.4, 1.0, 0.75, plat_h=0.2, plat_pad=0.3, roof_h=0.75)
    hall(b, 0, 42.6, 2.8, 1.8, 1.0, plat_h=0.35, plat_pad=0.45, roof_h=1.0)
    wall_ring(b, -3.2, 40.3, 3.2, 45.4, h=0.5, gate=False)
    for sx in (-1, 1):
        pavilion(b, sx * 8.5, 41.5, 1.4, 0.85, plat_h=0.25)
        hall(b, sx * 12.0, 44.8, 2.0, 1.2, 0.75, plat_h=0.2, plat_pad=0.3, stair=False, roof_h=0.75)
    rv, rf = icosphere(10.0, 45.3, FLOOR + 0.3, 1.9, sub=1, squash=0.75)
    rv = [(x, y, max(z, FLOOR)) for (x, y, z) in rv]
    b.add(rv, rf, ROCK)
    pavilion(b, 10.0, 45.3, 0.9, 0.55, z0=FLOOR + 1.6, plat_h=0.08, double=False)
    for _ in range(14):
        bush(b, random.uniform(-13, 13), random.uniform(39.5, 46.5), random.uniform(0.5, 0.8))
    b.build()
    tree_patch(-13.5, 39.3, -4.0, 46.6, 18, (0.7, 1.05))
    tree_patch(4.0, 39.3, 13.5, 46.6, 15, (0.7, 1.05))
    for x in (-5.8, 5.8):
        TREES.append((x, 40.0, 1.1, FLOOR)); TREES.append((x, 44.6, 1.0, FLOOR))

# ----------------------------------------------------------------------------- 东西两翼
def wings():
    b = B("Wings")
    for sx in (-1, 1):
        xa, xb = (sx * 30.0, sx * 16.0) if sx < 0 else (16.0, 30.0)
        wall_ring(b, xa, -28.5, xb, -14.5)
        hall(b, sx * 23.0, -23.5, 3.4, 1.9, 1.05, plat_h=0.35, plat_pad=0.45, roof_h=1.0)
        hall(b, sx * 23.0, -18.8, 2.8, 1.5, 0.85, plat_h=0.25, plat_pad=0.35, roof_h=0.85)
        hall(b, sx * 23.0, -26.8, 1.6, 0.8, 0.55, plat_h=0.1, plat_pad=0.2, roof_h=0.5)
        if sx > 0:
            wall_ring(b, 16.0, -14.5, 30.0, -7.0, gate=False)
            hall(b, 23.0, -10.5, 3.2, 1.7, 1.15, plat_h=0.3, plat_pad=0.4, roof_mat=BLACK_TILE, roof_h=1.0, double=True)
            tree_patch(17.5, -14.0, 28.5, -8.0, 7, (0.6, 0.9))
        else:
            tree_patch(-29.5, -13.5, -16.5, -7.5, 9, (0.6, 0.95))
        for cx in (12.8, 19.2):
            for cy in (22.5, 28.7, 34.9):
                compound(b, sx * cx, cy, 5.8, 5.9, 2.4, 1.35, 0.72)
        if sx < 0:
            wall_ring(b, -18.0, 13.5, -11.0, 20.5)
            hall(b, -14.5, 17.8, 2.8, 1.4, 0.95, plat_h=0.25, plat_pad=0.35, roof_h=0.9)
            wall_ring(b, -24.0, 36.5, -15.0, 46.5, gate=False)
            hall(b, -19.5, 44.0, 2.0, 1.2, 0.8, plat_h=0.2, plat_pad=0.3, roof_h=0.8)
            pavilion(b, -19.5, 39.5, 1.2, 0.75)
            tree_patch(-23.5, 37.0, -15.5, 46.0, 12, (0.6, 1.0))
        else:
            wall_ring(b, 11.0, 12.0, 18.0, 20.5)
            hall(b, 14.5, 17.0, 3.0, 1.7, 1.1, plat_h=0.3, plat_pad=0.4, roof_h=1.0)
            wall_ring(b, 11.0, 2.5, 18.0, 11.5)
            hall(b, 14.5, 7.5, 2.6, 1.4, 0.9, plat_h=0.2, plat_pad=0.35, roof_h=0.85)
            wall_ring(b, 18.5, 2.5, 24.0, 11.5, gate=False)
            hall(b, 21.2, 7.5, 2.2, 1.2, 0.8, plat_h=0.2, plat_pad=0.3, roof_h=0.75)
    wall_ring(b, 25.0, -11.0, 36.0, 44.0, h=0.8, gate=False)
    hall(b, 30.5, -8.5, 2.4, 1.1, 0.8, plat_h=0.2, plat_pad=0.3, roof_h=0.8)
    hall(b, 30.5, -3.0, 2.6, 1.1, 0.8, plat_h=0.2, plat_pad=0.3, roof_h=0.8)
    box(b, 30.5, 6.5, FLOOR, 9.0, 12.0, 0.45, MARBLE)
    hall(b, 30.5, 3.5, 4.0, 2.3, 1.3, double=True, plat_h=0.2, plat_pad=0.4, roof_h=1.2, z0=FLOOR + 0.45)
    hall(b, 30.5, 9.5, 3.6, 1.9, 1.1, plat_h=0.15, plat_pad=0.35, roof_h=1.0, z0=FLOOR + 0.45)
    for cy in (16.0, 22.0, 28.0):
        hall(b, 30.5, cy, 3.4, 1.7, 0.9, plat_h=0.2, plat_pad=0.35, roof_h=0.9)
        corridor(b, 26.5, cy, 0.9, 5.0); corridor(b, 34.5, cy, 0.9, 5.0)
    wall(b, 25.0, 13.0, 36.0, 13.0)
    hall(b, 33.2, 36.0, 2.4, 1.9, 1.6, double=True, plat_h=0.25, plat_pad=0.35, roof_h=1.0)
    hall(b, 33.2, 39.8, 2.2, 1.1, 0.75, plat_h=0.15, plat_pad=0.3, roof_h=0.7)
    pavilion(b, 27.5, 36.5, 1.2, 0.75)
    tree_patch(26.0, 32.0, 31.5, 43.0, 12, (0.6, 1.0))
    wall_ring(b, -33.5, 7.0, -21.5, 18.0, h=0.8)
    hall(b, -27.5, 13.0, 4.4, 2.3, 1.3, double=True, plat_h=0.3, plat_pad=0.45, roof_h=1.2)
    hall(b, -27.5, 8.5, 2.2, 1.0, 0.75, plat_h=0.2, plat_pad=0.3, roof_h=0.7)
    wall_ring(b, -33.5, -4.0, -21.5, 7.0, h=0.6, gate=False)
    tree_patch(-32.5, -3.0, -22.5, 6.0, 16, (0.6, 1.0))
    pavilion(b, -27.5, 1.5, 1.3, 0.75)
    wall_ring(b, -33.5, 18.0, -24.5, 27.0)
    hall(b, -29.0, 23.0, 3.2, 1.7, 1.0, plat_h=0.25, plat_pad=0.35, roof_h=0.9)
    wall_ring(b, -33.5, 27.0, -24.5, 36.0)
    hall(b, -29.0, 32.0, 2.8, 1.5, 0.9, plat_h=0.2, plat_pad=0.35, roof_h=0.85)
    wall_ring(b, -33.5, 36.0, -24.5, 44.0, gate=False)
    hall(b, -29.0, 40.5, 2.6, 1.4, 0.9, plat_h=0.2, plat_pad=0.35, roof_h=0.85)
    tree_patch(-33.0, 37.0, -25.0, 43.5, 8, (0.6, 0.9))
    hall(b, -20.8, 27.5, 1.9, 1.5, 1.0, plat_h=0.2, plat_pad=0.3, roof_h=0.5, double=True, stair=False)
    box(b, -20.8, 27.5, FLOOR + 2.3, 1.3, 1.1, 0.8, BODY)
    box(b, -20.8, 27.5, FLOOR + 2.95, 1.45, 1.25, 0.15, EAVE)
    hip_roof(b, -20.8, 27.5, FLOOR + 3.15, 2.3, 2.1, 0.9, ridge=0.0)
    for sx in (-1, 1):
        for cy in range(-44, 44, 4):
            corridor(b, sx * 35.9, cy + 1.0, 1.1, 3.0, roof_mat=GREY_TILE, h=0.4)
        for cy in (-40.5, -36.5):
            corridor(b, sx * 31.5, cy, 3.8, 1.1, roof_mat=GREY_TILE, h=0.4)
            corridor(b, sx * 25.5, cy, 3.8, 1.1, roof_mat=GREY_TILE, h=0.4)
        for cy in (-44.8, -41.3):
            corridor(b, sx * 13.0, cy, 5.5, 1.1, roof_mat=GREY_TILE, h=0.4)
        for cx in (12.0, 17.0, 22.0):
            corridor(b, sx * cx, 40.0, 2.8, 1.0, roof_mat=GREY_TILE, h=0.4)
            corridor(b, sx * cx, 44.0, 2.8, 1.0, roof_mat=GREY_TILE, h=0.4)
    b.build()

def outside_greenery():
    x0, y0, x1, y1 = ISL
    X0, Y0, X1, Y1 = MOAT_OUT
    b = B("Bushes")
    def ok(x, y):
        if X0 - 1.0 < x < X1 + 1.0 and Y0 - 1.0 < y < Y1 + 1.0:
            return False
        if abs(x) < 8.5 and y < Y0:            # 桥南广场
            return False
        if abs(x) < 21.0 and y > HILL_C[1] - 11.5:   # 景山范围
            return False
        if abs(x) < 1.5 and y > Y1:            # 北面御道
            return False
        return True
    n = 0
    while n < 420:
        x, y = random.uniform(x0 + 1.0, x1 - 1.0), random.uniform(y0 + 1.0, y1 - 1.0)
        if not ok(x, y):
            continue
        TREES.append((x, y, random.uniform(0.75, 1.3), 0.0))
        n += 1
    for _ in range(240):
        x, y = random.uniform(x0 + 0.6, x1 - 0.6), random.uniform(y0 + 0.6, y1 - 0.6)
        if ok(x, y):
            bush(b, x, y, random.uniform(0.5, 0.9), z0=0.0)
    for y in range(int(Y0) - 4, int(y0) + 3, -3):
        for sx in (-1, 1):
            TREES.append((sx * 9.5 + random.uniform(-0.3, 0.3), y + random.uniform(-0.4, 0.4), random.uniform(0.9, 1.2), 0.0))
    b.build()

# ----------------------------------------------------------------------------- 相机 / 灯光 / 世界
CAM = {}
def fit_camera(cam, target, hx, hy, pitch, dist, fill=(0.94, 0.92)):
    """保持方位和俯角不变，平移视线落点、调整距离，让整个沙盘（含切面的尖底和树梢）落在画面里并居中。
    原来落点和距离是手调的：沙盘左侧和底部伸出了画面，上面三分之一却空着。"""
    from bpy_extras.object_utils import world_to_camera_view
    bpy.context.view_layer.update()
    pts = []
    for ob in COL.objects:
        if ob.type != 'MESH' or ob.name.startswith("Backdrop"):
            continue
        mw = ob.matrix_world
        if ob.name.split('.')[0] == "Island":
            pts += [mw @ v.co for v in ob.data.vertices]          # 岛体用真实顶点（包围盒的底角远大于尖底）
        else:
            pts += [mw @ mathutils.Vector(c) for c in ob.bound_box]
    target = mathutils.Vector(target)
    rx, ry = scene.render.resolution_x, scene.render.resolution_y
    for _ in range(10):
        cam.location = (target.x + hx * dist * math.cos(pitch), target.y + hy * dist * math.cos(pitch),
                        target.z + dist * math.sin(pitch))
        cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
        bpy.context.view_layer.update()
        uv = [world_to_camera_view(scene, cam, p) for p in pts]
        u0, u1 = min(p.x for p in uv), max(p.x for p in uv)
        v0, v1 = min(p.y for p in uv), max(p.y for p in uv)
        m3 = cam.matrix_world.to_3x3()
        W = dist * cam.data.sensor_width / cam.data.lens
        H = W * ry / rx
        target += (m3 @ mathutils.Vector((1, 0, 0))) * ((u0 + u1) / 2 - 0.5) * W \
                + (m3 @ mathutils.Vector((0, 1, 0))) * ((v0 + v1) / 2 - 0.5) * H
        dist *= max((u1 - u0) / fill[0], (v1 - v0) / fill[1])
    cam.location = (target.x + hx * dist * math.cos(pitch), target.y + hy * dist * math.cos(pitch),
                    target.z + dist * math.sin(pitch))
    cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
    bpy.context.view_layer.update()
    print(f"[fc] camera fit: target=({target.x:.2f}, {target.y:.2f}, {target.z:.2f}) dist={dist:.1f} "
          f"u={u0:.3f}..{u1:.3f} v={v0:.3f}..{v1:.3f}")
    return tuple(target), dist

def setup_camera_lights():
    scene.render.resolution_x, scene.render.resolution_y = 2048, 1792
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 48
    cam_data.sensor_width = 36
    cam = bpy.data.objects.new("Camera", cam_data)
    COL.objects.link(cam)
    target = (0.0, 0.0, -8.0)
    az = math.radians(33)
    dist = 212.0
    pitch = math.radians(37)
    hx, hy = math.sin(az), -math.cos(az)
    cam.location = (target[0] + hx * dist * math.cos(pitch), target[1] + hy * dist * math.cos(pitch),
                    target[2] + dist * math.sin(pitch))
    direction = mathutils.Vector(target) - cam.location
    cam.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    scene.camera = cam
    if "--nofit" not in argv:
        target, dist = fit_camera(cam, target, hx, hy, pitch, dist)
    CAM.update(target=[round(v, 2) for v in target], dist=round(dist, 1))
    focus = bpy.data.objects.new("Focus", None)
    focus.location = (0, -6.0, 2.5)
    COL.objects.link(focus)
    cam_data.dof.use_dof = True
    cam_data.dof.focus_object = focus
    cam_data.dof.aperture_fstop = float(arg("--fstop", 1.6))    # 原来 1.0：近处和远处的屋顶糊成一片，看着像低分辨率

    sun_data = bpy.data.lights.new("Sun", 'SUN')
    sun_data.energy = 2.5
    sun_data.color = (1.0, 0.91, 0.76)
    sun_data.angle = math.radians(2.2)
    sun = bpy.data.objects.new("Sun", sun_data)
    COL.objects.link(sun)
    sun.rotation_euler = mathutils.Euler((math.radians(58), 0, math.radians(312)), 'XYZ')  # 西南偏南、仰角 32°

    if "--sunonly" in argv:
        sun_data.energy = 1.6
    if "--nosun" in argv:
        sun_data.energy = 0.0
    fill_data = bpy.data.lights.new("Fill", 'AREA')
    fill_data.energy = 600
    fill_data.size = 140
    fill_data.color = (0.80, 0.88, 1.0)
    fill = bpy.data.objects.new("Fill", fill_data)
    COL.objects.link(fill)
    fill.location = (-140, 60, 130)
    d = mathutils.Vector((0, 0, 0)) - fill.location
    fill.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    if "--sunonly" in argv:
        fill_data.energy = 0.0

    world = bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes["Background"]
    bg.inputs["Color"].default_value = (0.82, 0.88, 1.0, 1)
    bg.inputs["Strength"].default_value = 0.03 if "--sunonly" in argv else 0.3

    # 米色纯净背景：只对相机可见、不参与照明的自发光背板
    bd = principled("Backdrop", (1, 1, 1), rough=1.0, bevel=0)
    nt = bd.node_tree
    emit = nt.nodes.new("ShaderNodeEmission")
    emit.inputs["Strength"].default_value = 1.0
    grad = nt.nodes.new("ShaderNodeTexGradient")
    tc = nt.nodes.new("ShaderNodeTexCoord")
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Rotation"].default_value = (0, 0, math.radians(90))
    mp.inputs["Scale"].default_value = (1.0 / 900.0, 1, 1)
    mp.inputs["Location"].default_value = (0.55, 0, 0)
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.90, 0.85, 0.72, 1)
    ramp.color_ramp.elements[1].color = (0.94, 0.90, 0.79, 1)
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], grad.inputs["Vector"])
    nt.links.new(grad.outputs["Fac"], ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], nt.nodes["Material Output"].inputs["Surface"])
    me = bpy.data.meshes.new("Backdrop")
    S = 1600.0
    me.from_pydata([(-S, -S, 0), (S, -S, 0), (S, S, 0), (-S, S, 0)], [], [(0, 1, 2, 3)])
    me.materials.append(bd)
    plane = bpy.data.objects.new("Backdrop", me)
    COL.objects.link(plane)
    view_dir = (mathutils.Vector(target) - cam.location).normalized()
    plane.location = cam.location + view_dir * 700.0
    plane.rotation_euler = view_dir.to_track_quat('Z', 'Y').to_euler()
    for attr in ("visible_diffuse", "visible_glossy", "visible_transmission", "visible_volume_scatter", "visible_shadow"):
        if hasattr(plane, attr):
            setattr(plane, attr, False)

def setup_render():
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = SAMPLES
    scene.cycles.use_denoising = True
    try:
        scene.cycles.denoiser = 'OPENIMAGEDENOISE'
    except Exception:
        pass
    scene.cycles.max_bounces = 6
    scene.cycles.diffuse_bounces = 3
    scene.cycles.glossy_bounces = 3
    scene.cycles.transparent_max_bounces = 48   # 扫描树叶片 alpha 层数多
    scene.cycles.caustics_reflective = False
    scene.cycles.caustics_refractive = False
    scene.render.resolution_x = 2048
    scene.render.resolution_y = 1792
    scene.render.resolution_percentage = PCT
    scene.render.image_settings.file_format = 'PNG'
    scene.render.image_settings.color_mode = 'RGB'
    scene.render.filepath = OUT
    scene.render.use_persistent_data = True
    vs = scene.view_settings
    vs.view_transform = 'Standard'
    vs.look = 'None'
    vs.exposure = 0.2
    scene.render.filter_size = 1.6
    vs.gamma = 1.0
    print(f"[fc] view={vs.view_transform} look={vs.look} exposure={vs.exposure}")
    scene.render.film_transparent = False
    if "--border" in argv:
        i = argv.index("--border")
        x0, y0, x1, y1 = (float(v) for v in argv[i + 1:i + 5])
        scene.render.use_border = True
        scene.render.use_crop_to_border = True
        scene.render.border_min_x, scene.render.border_min_y = x0, y0
        scene.render.border_max_x, scene.render.border_max_y = x1, y1

# ----------------------------------------------------------------------------- 执行
t0 = time.time()
make_variants()
island()
ground()
water()
city_wall()
central_axis()
wings()
jingshan()
outside_greenery()
court_life()
for (x, y, s, z0) in TREES:
    plant(tree_kind(x, y, z0), x, y, s * 1.8, z=z0)   # 扫描树木按高度归一化，比原来的球体树冠瘦，放大一些才读得出
# 筒子河外岸的一排垂柳（河岸和环路之间）。放在所有种植之后，位置用自己的随机数，原有树木不受影响
_R = random.Random(2102)
_X0, _Y0, _X1, _Y1 = MOAT_OUT
_OFF = 1.55
_n = 0
for (ax, ay, bx, by) in ((_X0 - _OFF, _Y0 - _OFF, _X1 + _OFF, _Y0 - _OFF), (_X1 + _OFF, _Y0 - _OFF, _X1 + _OFF, _Y1 + _OFF),
                         (_X1 + _OFF, _Y1 + _OFF, _X0 - _OFF, _Y1 + _OFF), (_X0 - _OFF, _Y1 + _OFF, _X0 - _OFF, _Y0 - _OFF)):
    L = math.hypot(bx - ax, by - ay)
    t = _R.uniform(0.8, 1.6)
    while t < L - 0.8:
        x, y = ax + (bx - ax) * t / L, ay + (by - ay) * t / L
        t += _R.uniform(2.1, 3.3)
        if (abs(x) < 3.4 and (y < _Y0 or y > _Y1)) or (abs(y + 32.0) < 2.6 and abs(x) > _X1):
            continue                                   # 桥头留空
        if _R.random() < 0.12:
            continue                                   # 偶尔缺一棵
        plant("willow" if _R.random() < 0.8 else "tree", x + _R.uniform(-0.2, 0.2), y + _R.uniform(-0.2, 0.2),
              _R.uniform(0.85, 1.15) * 1.8, z=0.0)
        _n += 1
print(f"[fc] moat willows: {_n}")
setup_camera_lights()
print(f"[fc] scene built in {time.time() - t0:.1f}s, objects={len(COL.objects)}, trees={len(TREES)}")
print(f"[fc] roofs: curved={N_CURVED[0]}, plain={N_CURVED[1]}")
if "--export-glb" in argv:
    # 网页版：导出 glb + scene.json（见 tools/diorama_export.py），不渲染
    sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "tools")))
    import diorama_export as de
    def _vcol(mn, ob, co, nrm, vi=None):
        if mn == "Figure":
            # 网页的环境光比成图平，照搬成图的颜色会发粉；按 1.45 次方压深一档（在浏览器里对着成图调的）
            return (1, 1, 1) if co is None else tuple(c ** 1.45 for c in ob.data.attributes["figc"].data[vi].vector)
        if mn == "EarthCut":
            return de.strata(co.z) if co is not None else (1, 1, 1)
        if mn == "Leaf":
            if co is None:
                return (1, 1, 1)
            k = random.Random(ob.name).random()
            return tuple(a + (b - a) * k for a, b in zip((0.08, 0.24, 0.07), (0.34, 0.48, 0.14)))
        return None
    de.export_scene(arg("--export-glb", os.path.join(HERE, "web")), {"Backdrop"}, _vcol, uv_scale=1.0, ao_objects=(), extra={
        "title": "北京故宫", "unit_m": 10,
        "camera": {"target": CAM["target"], "az": 33, "dist": CAM["dist"], "pitch": 37, "lens": 48, "min_dist": 36, "max_dist": 460},
        "sun": {"euler_deg": [58, 0, 312], "color": [1.0, 0.91, 0.76], "strength": 2.5},
        "backdrop": [[0.90, 0.85, 0.72], [0.94, 0.90, 0.79]],
        "water": ["PondWater"], "bounds": list(ISL), "shadow_half": 110, "fog": [0.90, 0.87, 0.78],
        "lake": {"pscale": 4.0, "ripple": 0.12, "glitter": 0.0, "clear": 0.12, "reflRange": [0.17, 0.80], "distortion": 0.008,
                 "colDeep": list(W_DEEP), "colNear": list(W_NEAR), "colShore": list(W_SHORE)},
        "mat": {"StonePaving": {"repeat": 1.5}},
        "instances": FIG_INST,
        "plants": PLANTS, "plant_kinds": {k: len(v) for k, v in LIB_TREES.items()},
        "plant_src": {"maple": "tree", "ginkgo": "tree"},
        "plant_tint": {"maple": "rgba(165,58,28,0.68)", "ginkgo": "rgba(216,164,50,0.70)"}, "plant_billboard": True,
        "plant_light": {"sunGain": 0.76, "ambSky": [0.3, 0.32, 0.31], "ambGround": [0.14, 0.14, 0.1], "sat": 0.88, "ao": 0.45}})
    print(f"[fc] web export done in {time.time() - t0:.1f}s")
else:
    setup_render()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if SAVE_BLEND:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.splitext(OUT)[0] + ".blend")
    t1 = time.time()
    bpy.ops.render.render(write_still=True)
    print(f"[fc] rendered {OUT} in {time.time() - t1:.1f}s ({PCT}% / {SAMPLES} spp)")
