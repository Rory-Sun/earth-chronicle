# -*- coding: utf-8 -*-
"""
武汉黄鹤楼微缩立体模型（沙盘）— 过程化生成 + Cycles 渲染（Blender 5.x, headless）

用法：
  "D:/install/blender/blender.exe" --background --python yellow-crane/build_yellow_crane.py -- \
      [--pct 100] [--samples 128] [--out yellow-crane/output/yellow_crane/yellow_crane.png] [--save] [--nomist]
      [--sunonly] [--border x0 y0 x1 y1]

单位：1 个 Blender 单位 ≈ 12 米。y 轴正方向为北，x 轴正方向为东。江面 z = 0。
"""
import bpy, math, random, sys, time, os
import glob as _glob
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
TEX_DIR = os.path.normpath(os.path.join(HERE, "..", "assets", "textures_cc0"))   # ambientCG CC0 贴图（各沙盘共用）
OUT = os.path.abspath(arg("--out", os.path.join(HERE, "output", "yellow_crane", "yellow_crane.png")))
SAVE_BLEND = "--save" in argv
NOMIST = "--nomist" in argv
def arg3(name, default):
    """形如 --name r,g,b 的三个数。"""
    return tuple(float(v) for v in arg(name, default).split(","))
# 光线（调光时用命令行覆盖，默认值就是成图用的）。
# 原来是仰角 25°、强度 3.8、颜色 (1.0, 0.87, 0.68)、天光 0.3、补光 250：明亮干净，但说是夕照，暖色和长影子都不明显。
# 试过把环境光压到 0.16~0.22（阴影成了灰褐色，整张图发闷）和降曝光（背景跟着发灰），都不如原来。
# 定下来的是小幅调整：太阳低一点、强一点、暖一点，天光和补光各减一成多；过曝的比例和原来一样。
SUN_EL = float(arg("--sun-el", 20))             # 太阳仰角（度）
SUN_ENERGY = float(arg("--sun-energy", 4.6))
SUN_COL = arg3("--sun-col", "1.0,0.83,0.60")
SKY_STR = float(arg("--sky", 0.26))             # HDRI 天空的强度（环境光）
FILL_ENERGY = float(arg("--fill", 210))         # 冷色补光
FILL_COL = arg3("--fill-col", "0.78,0.88,1.0")
EXPOSURE = float(arg("--exposure", 0.1))
GRASS_K = arg3("--grass", "0.97,0.93,1.0")      # 草地颜色的倍数：绿得太艳，压一点
WEB = "--export-glb" in argv          # 网页导出模式：树木只记录实例数据，不加载模型
PLANTS = []                           # [kind, variant, x, y, z, height, rot]
random.seed(7)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
COL = bpy.data.collections.new("YellowCrane")
scene.collection.children.link(COL)

# ----------------------------------------------------------------------------- 材质工具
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

def tex_image(folder, kind, noncolor=True):
    path = _glob.glob(os.path.join(TEX_DIR, folder, f"*_{kind}.jpg"))[0]
    im = bpy.data.images.load(path, check_existing=True)
    if noncolor:
        im.colorspace_settings.name = 'Non-Color'
    return im

def texcoord(nt):
    tc = nt.nodes.get("TexCoordShared") or nt.nodes.new("ShaderNodeTexCoord")
    tc.name = "TexCoordShared"
    return tc

def tex_node(nt, folder, kind, scale, coord, noncolor=True, box=True):
    t = nt.nodes.new("ShaderNodeTexImage")
    t.image = tex_image(folder, kind, noncolor)
    t.projection = 'BOX' if (box and coord == 'Object') else 'FLAT'
    t.projection_blend = 0.3
    tc = texcoord(nt)
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (scale, scale, scale)
    nt.links.new(tc.outputs[coord], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], t.inputs["Vector"])
    return t

def base_normal(nt):
    n = nt.nodes.get("EdgeBevel")
    return n.outputs["Normal"] if n else None

def bump_node(nt, height_socket, strength, distance, prev_normal=None):
    """Bump 节点；prev_normal 为上一级法线（串联），否则接 Bevel 法线。"""
    bn = nt.nodes.new("ShaderNodeBump")
    bn.inputs["Strength"].default_value = strength
    bn.inputs["Distance"].default_value = distance
    nt.links.new(height_socket, bn.inputs["Height"])
    src = prev_normal if prev_normal is not None else base_normal(nt)
    if src is not None:
        nt.links.new(src, bn.inputs["Normal"])
    return bn

def tex_bump(nt, disp_node, strength, distance, prev_normal=None):
    pbs = nt.nodes["Principled BSDF"]
    bn = bump_node(nt, disp_node.outputs["Color"], strength, distance, prev_normal)
    nt.links.new(bn.outputs["Normal"], pbs.inputs["Normal"])
    return bn

def map_range(nt, socket, lo, hi, fmin=0.0, fmax=1.0):
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.inputs["From Min"].default_value = fmin
    mr.inputs["From Max"].default_value = fmax
    mr.inputs["To Min"].default_value = lo
    mr.inputs["To Max"].default_value = hi
    nt.links.new(socket, mr.inputs["Value"])
    return mr.outputs["Result"]

def mix_rgb(nt, a, b, fac=1.0, blend='MULTIPLY'):
    m = nt.nodes.new("ShaderNodeMix")
    m.data_type = 'RGBA'; m.blend_type = blend
    if isinstance(fac, (int, float)):
        m.inputs["Factor"].default_value = fac
    else:
        nt.links.new(fac, m.inputs["Factor"])
    nt.links.new(a, m.inputs[6]); nt.links.new(b, m.inputs[7])
    return m.outputs[2]

def mul_color(nt, a, b, fac=1.0):
    return mix_rgb(nt, a, b, fac, 'MULTIPLY')

def rgb(nt, c):
    n = nt.nodes.new("ShaderNodeRGB")
    n.outputs[0].default_value = (*c, 1)
    return n.outputs[0]

def noise(nt, scale, detail=4.0, coord="Object", distortion=0.0):
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = scale
    n.inputs["Detail"].default_value = detail
    if "Distortion" in n.inputs:
        n.inputs["Distortion"].default_value = distortion
    nt.links.new(texcoord(nt).outputs[coord], n.inputs["Vector"])
    return n

def ramp(nt, stops):
    """stops: [(pos, (r,g,b)), ...]"""
    r = nt.nodes.new("ShaderNodeValToRGB")
    cr = r.color_ramp
    cr.elements[0].position = stops[0][0]; cr.elements[0].color = (*stops[0][1], 1)
    cr.elements[1].position = stops[-1][0]; cr.elements[1].color = (*stops[-1][1], 1)
    for pos, c in stops[1:-1]:
        e = cr.elements.new(pos); e.color = (*c, 1)
    return r

def noise_mix(mat, c1, c2, scale, detail=4.0, bump=0.0, coord="Object"):
    nt = mat.node_tree
    p = nt.nodes["Principled BSDF"]
    n = noise(nt, scale, detail, coord)
    r = ramp(nt, [(0.3, c1), (0.7, c2)])
    nt.links.new(n.outputs["Fac"], r.inputs["Fac"])
    nt.links.new(r.outputs["Color"], p.inputs["Base Color"])
    if bump > 0:
        bn = bump_node(nt, n.outputs["Fac"], bump, 0.1)
        nt.links.new(bn.outputs["Normal"], p.inputs["Normal"])
    return mat

def tile_material(name, c1, c2, rough=0.3, coat=0.5, sc=0.38):
    """瓦顶：RoofingTiles014A 位移/粗糙度提供筒瓦起伏，颜色按 c1~c2 染色；屋面 UV 让瓦垄顺坡。"""
    m = principled(name, c1, rough=rough, coat=coat)
    nt = m.node_tree
    pbs = nt.nodes["Principled BSDF"]
    col = tex_node(nt, "RoofingTiles014A", "Color", sc, 'UV', noncolor=False)
    disp = tex_node(nt, "RoofingTiles014A", "Displacement", sc, 'UV')
    rgh = tex_node(nt, "RoofingTiles014A", "Roughness", sc, 'UV')
    ao = tex_node(nt, "RoofingTiles014A", "AmbientOcclusion", sc, 'UV')
    bw = nt.nodes.new("ShaderNodeRGBToBW")
    nt.links.new(col.outputs["Color"], bw.inputs["Color"])
    shade = map_range(nt, bw.outputs["Val"], 0.7, 1.3)
    nz = noise(nt, 5.0, 4.0)
    r = ramp(nt, [(0.3, c1), (0.7, c2)])
    nt.links.new(nz.outputs["Fac"], r.inputs["Fac"])
    c = mul_color(nt, r.outputs["Color"], shade)
    c = mul_color(nt, c, ao.outputs["Color"], 0.6)
    nt.links.new(c, pbs.inputs["Base Color"])
    nt.links.new(map_range(nt, rgh.outputs["Color"], rough * 0.6, rough * 1.5), pbs.inputs["Roughness"])
    tex_bump(nt, disp, 1.0, 0.1)
    return m

def leaf_material(name, c1, c2, sss=0.12, bump=0.9):
    m = principled(name, c1, rough=0.9, bevel=0)
    nt = m.node_tree
    p = nt.nodes["Principled BSDF"]
    if sss > 0 and "Subsurface Weight" in p.inputs:
        p.inputs["Subsurface Weight"].default_value = sss
        p.inputs["Subsurface Radius"].default_value = (0.3, 0.5, 0.1)
    oi = nt.nodes.new("ShaderNodeObjectInfo")
    r = ramp(nt, [(0.0, c1), (1.0, c2)])
    nt.links.new(oi.outputs["Random"], r.inputs["Fac"])
    nt.links.new(r.outputs["Color"], p.inputs["Base Color"])
    n2 = noise(nt, 28.0, 6.0)
    bn = bump_node(nt, n2.outputs["Fac"], bump, 0.08)
    nt.links.new(bn.outputs["Normal"], p.inputs["Normal"])
    return m

# ----------------------------------------------------------------------------- 材质
# 粉墙黛瓦：江南建筑
DARK_TILE = tile_material("DaiWa", (0.15, 0.16, 0.18), (0.27, 0.28, 0.30), rough=0.55, coat=0.15)
BRONZE_TILE = tile_material("BronzeTile", (0.30, 0.23, 0.13), (0.44, 0.35, 0.20), rough=0.45, coat=0.3)
WHITE_WALL = noise_mix(principled("FenQiang", (0.86, 0.85, 0.79), rough=0.85), (0.78, 0.77, 0.71), (0.90, 0.89, 0.84), 3.0, bump=0.15)
YELLOW_WALL = noise_mix(principled("HuangQiang", (0.80, 0.56, 0.20), rough=0.85), (0.72, 0.48, 0.16), (0.88, 0.66, 0.28), 3.0, bump=0.15)
RED_WALL = noise_mix(principled("ZhuQiang", (0.55, 0.12, 0.08), rough=0.8), (0.48, 0.10, 0.07), (0.62, 0.16, 0.10), 3.0)
WOOD = principled("Wood", (0.30, 0.17, 0.09), rough=0.55, coat=0.15)
COLUMN = principled("Column", (0.42, 0.11, 0.07), rough=0.5, coat=0.2)
LATTICE = principled("Lattice", (0.22, 0.13, 0.07), rough=0.5)
RIDGE = principled("Ridge", (0.11, 0.11, 0.12), rough=0.6)
FINIAL = principled("Finial", (1.0, 0.78, 0.25), rough=0.25, metal=1.0)
GRANITE = noise_mix(principled("Granite", (0.50, 0.50, 0.47), rough=0.8, bevel=0.05), (0.42, 0.42, 0.40), (0.60, 0.60, 0.57), 40.0, detail=6.0, bump=0.3)
BRICK = noise_mix(principled("Brick", (0.46, 0.28, 0.17), rough=0.85), (0.40, 0.24, 0.14), (0.54, 0.34, 0.21), 12.0, bump=0.2)
GREYBRICK = noise_mix(principled("GreyBrick", (0.40, 0.37, 0.33), rough=0.9), (0.34, 0.31, 0.28), (0.47, 0.44, 0.39), 12.0, bump=0.2)
TRUNK = principled("Trunk", (0.22, 0.14, 0.08), rough=0.9)
BOAT_WOOD = principled("BoatWood", (0.36, 0.22, 0.12), rough=0.5, coat=0.2)
BOAT_DECK = principled("BoatDeck", (0.58, 0.46, 0.30), rough=0.6)
BOAT_RED = principled("BoatRed", (0.55, 0.14, 0.10), rough=0.5, coat=0.2)

LEAF = leaf_material("Leaf", (0.13, 0.33, 0.12), (0.30, 0.48, 0.18), sss=0)
WILLOW = leaf_material("WillowLeaf", (0.38, 0.55, 0.19), (0.58, 0.70, 0.30), sss=0)
PINE = leaf_material("PineLeaf", (0.08, 0.24, 0.16), (0.20, 0.40, 0.26), sss=0)
PEACH = leaf_material("PeachBlossom", (0.92, 0.50, 0.58), (0.98, 0.74, 0.80), sss=0)
LOTUS_LEAF = leaf_material("LotusLeaf", (0.16, 0.40, 0.20), (0.27, 0.52, 0.27), sss=0, bump=0.4)
LOTUS_FLOWER = principled("LotusFlower", (0.98, 0.78, 0.85), rough=0.7, bevel=0)

# 青石板路（PavingStones128）
STONE = principled("StonePaving", (0.56, 0.55, 0.52), rough=0.9)
nt = STONE.node_tree
_c = tex_node(nt, "PavingStones128", "Color", 0.7, 'Object', noncolor=False)
_r = tex_node(nt, "PavingStones128", "Roughness", 0.7, 'Object')
_d = tex_node(nt, "PavingStones128", "Displacement", 0.7, 'Object')
_a = tex_node(nt, "PavingStones128", "AmbientOcclusion", 0.7, 'Object')
_col = mul_color(nt, _c.outputs["Color"], _a.outputs["Color"], 0.6)
_col = mul_color(nt, _col, rgb(nt, (1.05, 1.05, 1.02)))
nt.links.new(_col, nt.nodes["Principled BSDF"].inputs["Base Color"])
nt.links.new(map_range(nt, _r.outputs["Color"], 0.6, 0.95), nt.nodes["Principled BSDF"].inputs["Roughness"])
tex_bump(nt, _d, 0.7, 0.04)

# 草地（堤岸、岛上）
LAWN = principled("Lawn", (0.33, 0.46, 0.17), rough=0.95, bevel=0)
nt = LAWN.node_tree
_c = tex_node(nt, "Grass004", "Color", 0.9, 'Object', noncolor=False)
_d = tex_node(nt, "Grass004", "Displacement", 0.9, 'Object')
_n = noise(nt, 0.3, 3.0)
_rp = ramp(nt, [(0.3, (0.82, 0.80, 0.50)), (0.7, (1.05, 0.98, 0.72))])
nt.links.new(_n.outputs["Fac"], _rp.inputs["Fac"])
nt.links.new(mul_color(nt, _c.outputs["Color"], _rp.outputs["Color"]), nt.nodes["Principled BSDF"].inputs["Base Color"])
tex_bump(nt, _d, 0.9, 0.06)

# 地形：低处草地贴图，高处青绿山体（按高度渐变）、陡坡露岩
TERRAIN = principled("Terrain", (0.35, 0.48, 0.22), rough=0.95, bevel=0)
nt = TERRAIN.node_tree
_p = nt.nodes["Principled BSDF"]
_gc = tex_node(nt, "Grass004", "Color", 0.8, 'Object', noncolor=False)
_gd = tex_node(nt, "Grass004", "Displacement", 0.8, 'Object')
_sep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _sep.inputs["Vector"])
_n1 = noise(nt, 0.35, 3.0)
_lawn_tint = ramp(nt, [(0.3, tuple(a * k for a, k in zip((0.86, 0.84, 0.54), GRASS_K))), (0.7, tuple(a * k for a, k in zip((1.08, 1.02, 0.76), GRASS_K)))])
nt.links.new(_n1.outputs["Fac"], _lawn_tint.inputs["Fac"])
_grass_col = mul_color(nt, _gc.outputs["Color"], _lawn_tint.outputs["Color"])
_hr = ramp(nt, [(0.0, (0.20, 0.30, 0.14)), (0.4, (0.18, 0.28, 0.15)), (1.0, (0.20, 0.27, 0.16))])
nt.links.new(map_range(nt, _sep.outputs["Z"], 0.0, 1.0, 1.5, 22.0), _hr.inputs["Fac"])
_mn = noise(nt, 0.25, 5.0)
_mount_col = mul_color(nt, _hr.outputs["Color"], map_range(nt, _mn.outputs["Fac"], 0.72, 1.22))
_geo = nt.nodes.new("ShaderNodeNewGeometry")
_nsep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(_geo.outputs["Normal"], _nsep.inputs["Vector"])
_slope = map_range(nt, _nsep.outputs["Z"], 1.0, 0.0, 0.22, 0.45)
_rock_col = mul_color(nt, rgb(nt, (0.40, 0.40, 0.37)), map_range(nt, _mn.outputs["Fac"], 0.8, 1.15))
_mcol = mix_rgb(nt, _mount_col, _rock_col, _slope, 'MIX')
_zf = map_range(nt, _sep.outputs["Z"], 0.0, 1.0, 0.9, 3.4)
_fac = mix_rgb(nt, _grass_col, _mcol, _zf, 'MIX')
# 江岸：水线以上一道湿泥/块石护坡。按高度渐变，不跟着网格的格子走，岸线才不是锯齿
_bkn = noise(nt, 1.6, 4.0)
_bank_col = mul_color(nt, rgb(nt, (0.37, 0.335, 0.27)), map_range(nt, _bkn.outputs["Fac"], 0.75, 1.2))
_bank_col = mul_color(nt, _bank_col, map_range(nt, _sep.outputs["Z"], 0.5, 1.0, -0.02, 0.12))     # 贴水处更暗（湿）
_fac = mix_rgb(nt, _fac, _bank_col, map_range(nt, _sep.outputs["Z"], 1.0, 0.0, 0.15, 0.29), 'MIX')
nt.links.new(_fac, _p.inputs["Base Color"])
_mbump = noise(nt, 1.2, 6.0)
_bn2 = bump_node(nt, _mbump.outputs["Fac"], 0.45, 0.6)
tex_bump(nt, _gd, 0.6, 0.06, prev_normal=_bn2.outputs["Normal"])

# 湖床：浅处沙色，深处墨绿
LAKEBED = principled("LakeBed", (0.30, 0.42, 0.30), rough=0.9, bevel=0)
nt = LAKEBED.node_tree
_sep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _sep.inputs["Vector"])
_br = ramp(nt, [(0.0, (0.22, 0.17, 0.11)), (0.6, (0.34, 0.27, 0.18)), (1.0, (0.44, 0.37, 0.26))])
nt.links.new(map_range(nt, _sep.outputs["Z"], 0.0, 1.0, -1.8, -0.1), _br.inputs["Fac"])
_bn = noise(nt, 0.5, 4.0)
nt.links.new(mul_color(nt, _br.outputs["Color"], map_range(nt, _bn.outputs["Fac"], 0.8, 1.15)), nt.nodes["Principled BSDF"].inputs["Base Color"])
_bd = tex_node(nt, "Grass004", "Displacement", 0.6, 'Object')
tex_bump(nt, _bd, 0.5, 0.08)

# 湖水：透射 + 多层波纹；阴影光线按透明处理（否则湖底一片死黑）
WATER = principled("RiverWater", (0.31, 0.33, 0.19), rough=0.035, spec=0.6, bevel=0)
POND = principled("PondGreen", (0.07, 0.16, 0.12), rough=0.04, spec=0.7, bevel=0)      # 园池的清水（江水是浑黄的）
nt = WATER.node_tree
_p = nt.nodes["Principled BSDF"]
# 水色：顺流方向深浅不一的泥沙条带（细的叠在宽的上面），近岸水浅处偏黄；"depth" 是江面网格上的逐顶点属性（离岸多远）
def _streak(sx, sy):
    rot = nt.nodes.new("ShaderNodeVectorRotate"); rot.rotation_type = 'Z_AXIS'
    rot.inputs["Angle"].default_value = -math.radians(72.0)          # 把流向（约北偏东 18°）转到 X 轴上
    nt.links.new(texcoord(nt).outputs["Object"], rot.inputs["Vector"])
    mp = nt.nodes.new("ShaderNodeMapping")
    mp.inputs["Scale"].default_value = (sx, sy, 1.0)
    nt.links.new(rot.outputs["Vector"], mp.inputs["Vector"])
    n = nt.nodes.new("ShaderNodeTexNoise")
    n.inputs["Scale"].default_value = 1.0; n.inputs["Detail"].default_value = 5.0
    if "Distortion" in n.inputs:
        n.inputs["Distortion"].default_value = 0.5
    nt.links.new(mp.outputs["Vector"], n.inputs["Vector"])
    return n.outputs["Fac"]
_sfac = mix_rgb(nt, _streak(0.05, 0.42), _streak(0.016, 0.10), 0.5, 'MIX')
_sr = ramp(nt, [(0.36, (0.245, 0.285, 0.170)), (0.50, (0.310, 0.330, 0.190)), (0.64, (0.395, 0.375, 0.215))])
nt.links.new(_sfac, _sr.inputs["Fac"])
_at = nt.nodes.new("ShaderNodeAttribute"); _at.attribute_name = "depth"
_shore = map_range(nt, _at.outputs["Fac"], 0.55, 0.0, 0.0, 8.0)
_bodyc = mix_rgb(nt, _sr.outputs["Color"], rgb(nt, (0.46, 0.41, 0.24)), _shore, 'MIX')
_bodyc = mul_color(nt, _bodyc, rgb(nt, arg3("--rbody", "1.0,1.0,1.0")))
nt.links.new(_bodyc, _p.inputs["Base Color"])        # Principled 只留给网页导出读颜色
# 水面：和西湖、苏州园林同一做法。水体色用平法线的漫反射（不随波纹明暗，仍接收桥和船的投影），
# 上面叠加菲涅耳加权的镜面倒影，波纹只扰动倒影；顺流的风痕决定哪里平静如镜、哪里被吹皱。
# 原来整个江面是带凹凸的 Principled：波纹像刻在泥地上的浮雕，天空几乎映不出来，一整片均匀的土黄，像泥滩。
_out = nt.nodes["Material Output"]
for _l in [l for l in nt.links if l.to_node == _out]:
    nt.links.remove(_l)
def _mrc(sock, lo, hi, fmin=0.0, fmax=1.0):
    q = map_range(nt, sock, lo, hi, fmin, fmax); q.node.clamp = True
    return q
_calm = _mrc(_streak(0.030, 0.105), 0.0, 1.0, 0.44, 0.60)          # 顺流方向拉长的风痕
_rf = nt.nodes.new("ShaderNodeMath"); _rf.operation = 'SUBTRACT'
_rf.inputs[0].default_value = 1.0; nt.links.new(_calm, _rf.inputs[1])
_ruf = _rf.outputs[0]
_w1 = noise(nt, 0.9, 5.0, distortion=0.4)
_b1 = bump_node(nt, _w1.outputs["Fac"], 0.07, 0.25)
_w2 = noise(nt, 5.0, 3.0)
_b2 = bump_node(nt, _w2.outputs["Fac"], 0.1, 0.05, prev_normal=_b1.outputs["Normal"])
nt.links.new(_mrc(_ruf, 0.03, 0.34), _b2.inputs["Strength"])
_nrm = _b2.outputs["Normal"]
_body = nt.nodes.new("ShaderNodeBsdfDiffuse")
nt.links.new(_bodyc, _body.inputs["Color"])
_gl = nt.nodes.new("ShaderNodeBsdfGlossy")
_gl.inputs["Color"].default_value = (*arg3("--rgloss", "0.95,0.93,0.86"), 1)
nt.links.new(_mrc(_ruf, 0.014, 0.11), _gl.inputs["Roughness"])
nt.links.new(_nrm, _gl.inputs["Normal"])
_fr = nt.nodes.new("ShaderNodeFresnel")
_fr.inputs["IOR"].default_value = 1.33
nt.links.new(_nrm, _fr.inputs["Normal"])
_RREFL = (float(arg("--rrefl0", 0.20)), float(arg("--rrefl1", 0.78)))      # 倒影权重：正视 / 掠视
_surf = nt.nodes.new("ShaderNodeMixShader")
nt.links.new(_mrc(_fr.outputs["Fac"], _RREFL[0], _RREFL[1], 0.02, 0.30), _surf.inputs[0])
nt.links.new(_body.outputs[0], _surf.inputs[1]); nt.links.new(_gl.outputs[0], _surf.inputs[2])
nt.links.new(_surf.outputs[0], _out.inputs["Surface"])

# 地形切面：Rock051 层状岩 + 高度分层染色 + 裂缝
EARTH = principled("EarthCut", (0.40, 0.29, 0.19), rough=0.95, bevel=0)
nt = EARTH.node_tree
_p = nt.nodes["Principled BSDF"]
# 切面的纹理：岩石贴图 0.14 → 0.26（原来一张贴图铺七个单位，石纹被放大成糊的色块）；
# 分层的波纹扭曲 4.0 → 0.8、层厚减半：原来扭曲太大，在切面的每个折面上都成了人字形的折线，不像沉积层
_CUT = arg3("--cut", "0.26,0.8,0.8")
_c = tex_node(nt, "Rock051", "Color", _CUT[0], 'Object', noncolor=False)
_r = tex_node(nt, "Rock051", "Roughness", _CUT[0], 'Object')
_d = tex_node(nt, "Rock051", "Displacement", _CUT[0], 'Object')
_wv = nt.nodes.new("ShaderNodeTexWave")
_wv.wave_type = 'BANDS'; _wv.bands_direction = 'Z'
_wv.inputs["Scale"].default_value = _CUT[1]
_wv.inputs["Distortion"].default_value = _CUT[2]
_wv.inputs["Detail"].default_value = 3.0
nt.links.new(texcoord(nt).outputs["Object"], _wv.inputs["Vector"])
_er = ramp(nt, [(0.15, (1.7, 1.45, 1.1)), (0.5, (2.6, 2.3, 1.8)), (0.85, (3.2, 2.9, 2.4))])
nt.links.new(_wv.outputs["Fac"], _er.inputs["Fac"])
nt.links.new(mul_color(nt, _c.outputs["Color"], _er.outputs["Color"]), _p.inputs["Base Color"])
nt.links.new(map_range(nt, _r.outputs["Color"], 0.7, 1.0), _p.inputs["Roughness"])
_cr = nt.nodes.new("ShaderNodeTexVoronoi")
_cr.feature = 'DISTANCE_TO_EDGE'
_cr.inputs["Scale"].default_value = 0.3
nt.links.new(texcoord(nt).outputs["Object"], _cr.inputs["Vector"])
_crr = ramp(nt, [(0.0, (0, 0, 0)), (0.12, (1, 1, 1))])
nt.links.new(_cr.outputs["Distance"], _crr.inputs["Fac"])
_cb = bump_node(nt, _crr.outputs["Color"], 0.8, 0.8)
tex_bump(nt, _d, 1.2, 0.5, prev_normal=_cb.outputs["Normal"])
# 远景空气透视：按视距把表面向雾色混合（只对相机光线生效，比体积雾便宜得多）
def add_fog(mat, near=240.0, far=460.0, maxf=0.12, color=(0.92, 0.88, 0.78)):
    nt = mat.node_tree
    out = next((n for n in nt.nodes if n.type == 'OUTPUT_MATERIAL' and n.is_active_output), None) or nt.nodes.get("Material Output")
    if out is None:
        return
    link = next((l for l in nt.links if l.to_node == out and l.to_socket.name == "Surface"), None)
    if link is None:
        return
    src = link.from_socket
    nt.links.remove(link)
    cam = nt.nodes.new("ShaderNodeCameraData")
    fac = map_range(nt, cam.outputs["View Distance"], 0.0, maxf, near, far)
    lp = nt.nodes.new("ShaderNodeLightPath")
    mul = nt.nodes.new("ShaderNodeMath"); mul.operation = 'MULTIPLY'
    nt.links.new(fac, mul.inputs[0]); nt.links.new(lp.outputs["Is Camera Ray"], mul.inputs[1])
    em = nt.nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = (*color, 1)
    em.inputs["Strength"].default_value = 0.75
    mx = nt.nodes.new("ShaderNodeMixShader")
    nt.links.new(mul.outputs[0], mx.inputs[0])
    nt.links.new(src, mx.inputs[1])
    nt.links.new(em.outputs["Emission"], mx.inputs[2])
    nt.links.new(mx.outputs["Shader"], out.inputs["Surface"])

# 石矶的岩壁：Rock051 岩石贴图，朝上的面生苔，贴水处发暗
CLIFF = principled("HillRock", (0.42, 0.40, 0.36), rough=0.92, bevel=0)
nt = CLIFF.node_tree
_p = nt.nodes["Principled BSDF"]
_c = tex_node(nt, "Rock051", "Color", 0.20, 'Object', noncolor=False)
_d = tex_node(nt, "Rock051", "Displacement", 0.20, 'Object')
_cn = noise(nt, 0.45, 4.0)
_col = mul_color(nt, _c.outputs["Color"], rgb(nt, (2.5, 2.3, 2.0)))
_col = mul_color(nt, _col, map_range(nt, _cn.outputs["Fac"], 0.72, 1.18))
_geo = nt.nodes.new("ShaderNodeNewGeometry")
_gs = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(_geo.outputs["Normal"], _gs.inputs["Vector"])
_mn = noise(nt, 1.3, 4.0)
_moss = mul_color(nt, rgb(nt, (0.17, 0.24, 0.11)), map_range(nt, _mn.outputs["Fac"], 0.7, 1.3))
_mf = nt.nodes.new("ShaderNodeMath"); _mf.operation = 'MULTIPLY'
nt.links.new(map_range(nt, _gs.outputs["Z"], 0.0, 1.0, 0.42, 0.72), _mf.inputs[0])
nt.links.new(map_range(nt, _mn.outputs["Fac"], 0.35, 1.0, 0.35, 0.6), _mf.inputs[1])
_col = mix_rgb(nt, _col, _moss, _mf.outputs[0], 'MIX')
_ps = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _ps.inputs["Vector"])
_col = mul_color(nt, _col, map_range(nt, _ps.outputs["Z"], 0.55, 1.0, 0.0, 0.5))
nt.links.new(_col, _p.inputs["Base Color"])
tex_bump(nt, _d, 1.0, 0.35)

# 石矶的岩块（crag()）：底色来自岩石贴图，每块的深浅、冷暖写在逐顶点属性 rockc 里；
# 雨水顺着岩面淌下来的暗痕、朝上的面长的苔和草、贴水一截的湿色，由材质按位置和朝向加
CRAG = principled("CragRock", (0.60, 0.57, 0.52), rough=0.92, bevel=0)
nt = CRAG.node_tree
_p = nt.nodes["Principled BSDF"]
_CRK = arg3("--crag", "2.85,2.65,2.35")
_c = tex_node(nt, "Rock051", "Color", 0.55, 'Object', noncolor=False)
_d = tex_node(nt, "Rock051", "Displacement", 0.55, 'Object')
_at = nt.nodes.new("ShaderNodeAttribute"); _at.attribute_name = "rockc"
_col = mul_color(nt, _c.outputs["Color"], rgb(nt, _CRK))               # 贴图本身很暗
_col = mul_color(nt, _col, _at.outputs["Color"])
_smp = nt.nodes.new("ShaderNodeMapping")
_smp.inputs["Scale"].default_value = (1.7, 1.7, 0.13)                   # 竖向拉长的噪波：雨痕
nt.links.new(texcoord(nt).outputs["Object"], _smp.inputs["Vector"])
_sn = nt.nodes.new("ShaderNodeTexNoise")
_sn.inputs["Scale"].default_value = 1.0; _sn.inputs["Detail"].default_value = 5.0
nt.links.new(_smp.outputs["Vector"], _sn.inputs["Vector"])
_stk = map_range(nt, _sn.outputs["Fac"], 0.55, 1.0, 0.36, 0.50); _stk.node.clamp = True
_col = mul_color(nt, _col, _stk)
_ln = noise(nt, 2.6, 5.0)                                               # 地衣一样的浅斑
_lk = map_range(nt, _ln.outputs["Fac"], 1.0, 1.22, 0.60, 0.72); _lk.node.clamp = True
_col = mul_color(nt, _col, _lk)
_geo = nt.nodes.new("ShaderNodeNewGeometry")
_gs = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(_geo.outputs["True Normal"], _gs.inputs["Vector"])
_mn = noise(nt, 0.9, 4.0)
_moss = mul_color(nt, rgb(nt, (0.15, 0.21, 0.09)), map_range(nt, _mn.outputs["Fac"], 0.7, 1.35))
_mf = nt.nodes.new("ShaderNodeMath"); _mf.operation = 'MULTIPLY'
_mz = map_range(nt, _gs.outputs["Z"], 0.0, 1.0, 0.55, 0.85); _mz.node.clamp = True
_mq = map_range(nt, _mn.outputs["Fac"], 0.0, 1.0, 0.44, 0.60); _mq.node.clamp = True    # 苔成片，不是每个台阶都绿
nt.links.new(_mz, _mf.inputs[0]); nt.links.new(_mq, _mf.inputs[1])
_col = mix_rgb(nt, _col, _moss, _mf.outputs[0], 'MIX')
_ps = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _ps.inputs["Vector"])
_wet = map_range(nt, _ps.outputs["Z"], 0.50, 1.0, 0.05, 0.70); _wet.node.clamp = True
_col = mul_color(nt, _col, _wet)
nt.links.new(_col, _p.inputs["Base Color"])
tex_bump(nt, _d, 1.0, 0.22)

for _m in list(bpy.data.materials):
    add_fog(_m)

# ----------------------------------------------------------------------------- 网格构建器
class MeshB:
    def __init__(self, name):
        self.name, self.v, self.f, self.m, self.mats = name, [], [], [], []
        self.uv = []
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
                    # 没给 UV 的面按朝向做盒式投影。原来一律取 (x, y)，竖直的面上贴图被拉成竖条（成图的材质用物体坐标，不受影响；网页版用 UV）
                    ax, ay, az = (abs(c) for c in poly.normal)
                    for li in poly.loop_indices:
                        co = me.vertices[me.loops[li].vertex_index].co
                        data[li].uv = (co.x, co.y) if (az >= ax and az >= ay) else ((co.y, co.z) if ax >= ay else (co.x, co.z))
                else:
                    for k, li in enumerate(poly.loop_indices):
                        data[li].uv = fuv[k]
        me.update()
        ob = bpy.data.objects.new(self.name, me)
        ob.location = loc
        ob.rotation_euler = (0, 0, rot)
        COL.objects.link(ob)
        return ob
B = MeshB

def box_geo(cx, cy, z0, w, d, h):
    hw, hd, z1 = w / 2, d / 2, z0 + h
    v = [(cx - hw, cy - hd, z0), (cx + hw, cy - hd, z0), (cx + hw, cy + hd, z0), (cx - hw, cy + hd, z0),
         (cx - hw, cy - hd, z1), (cx + hw, cy - hd, z1), (cx + hw, cy + hd, z1), (cx - hw, cy + hd, z1)]
    f = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    return v, f

def box(b, cx, cy, z0, w, d, h, mat):
    v, f = box_geo(cx, cy, z0, w, d, h)
    b.add(v, f, mat)

def rbox(b, cx, cy, z0, w, d, h, mat, ang):
    """绕 (cx, cy) 旋转 ang 的长方体。"""
    v, f = box_geo(0, 0, z0, w, d, h)
    c, s = math.cos(ang), math.sin(ang)
    v = [(cx + x * c - y * s, cy + x * s + y * c, z) for (x, y, z) in v]
    b.add(v, f, mat)

def prism(b, cx, cy, z0, r, h, mat, n=8, phase=0.0):
    v = [(cx + r * math.cos(2 * math.pi * i / n + phase), cy + r * math.sin(2 * math.pi * i / n + phase), z0) for i in range(n)]
    v += [(x, y, z0 + h) for (x, y, _) in v]
    f = [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    f.append(tuple(range(n, 2 * n)))
    f.append(tuple(reversed(range(n))))
    b.add(v, f, mat)

def _face_uv(verts, face):
    a, b2, c = (mathutils.Vector(verts[i]) for i in face[:3])
    nv = (b2 - a).cross(c - a)
    use_y = abs(nv.x) > abs(nv.y)
    return [((verts[i][1] if use_y else verts[i][0]), verts[i][2] * 1.7) for i in face]

def cone(b, cx, cy, z0, r0, r1, h, mat, n=8, phase=0.0, uv=True):
    """圆台（r0 底半径，r1 顶半径）。"""
    v = [(cx + r0 * math.cos(2 * math.pi * i / n + phase), cy + r0 * math.sin(2 * math.pi * i / n + phase), z0) for i in range(n)]
    v += [(cx + r1 * math.cos(2 * math.pi * i / n + phase), cy + r1 * math.sin(2 * math.pi * i / n + phase), z0 + h) for i in range(n)]
    f = [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)]
    f.append(tuple(range(n, 2 * n)))
    f.append(tuple(reversed(range(n))))
    b.add(v, f, mat, uvs=[_face_uv(v, ff) for ff in f] if uv else None)

def rod(b, p0, p1, t, mat, lift=0.0):
    p0, p1 = mathutils.Vector(p0), mathutils.Vector(p1)
    d = (p1 - p0).normalized()
    up = mathutils.Vector((0, 0, 1))
    side = d.cross(up)
    if side.length < 1e-4:
        side = mathutils.Vector((1, 0, 0))
    side.normalize()
    nv = side.cross(d).normalized()
    if nv.z < 0:
        nv = -nv
    v = []
    for p in (p0, p1):
        base = p + nv * lift
        v += [tuple(base - side * t), tuple(base + side * t), tuple(base + side * t + nv * (t * 1.6)),
              tuple(base - side * t + nv * (t * 1.6))]
    f = [(0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7), (0, 3, 2, 1), (4, 5, 6, 7)]
    b.add(v, f, mat)

def disc(b, cx, cy, z, r, mat, n=9, tilt=(0.0, 0.0), dip=0.0):
    v = [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n),
          z + tilt[0] * r * math.cos(2 * math.pi * i / n) + tilt[1] * r * math.sin(2 * math.pi * i / n)) for i in range(n)]
    v.append((cx, cy, z - dip))
    f = [(i, (i + 1) % n, n) for i in range(n)]
    b.add(v, f, mat)

def _shell(b, top, faces, loop_n, mat, t=0.12):
    """把屋面（顶点列表 top，前 loop_n 个为檐口环）加厚成壳体。"""
    bot = [(x, y, z - t) for (x, y, z) in top]
    n = len(top)
    fs = list(faces)
    fs += [tuple(n + i for i in reversed(f)) for f in faces]
    for i in range(loop_n):
        j = (i + 1) % loop_n
        fs.append((i, n + i, n + j, j))
    allv = top + bot
    b.add(allv, fs, mat, uvs=[_face_uv(allv, f) for f in fs])

def eave_loop(w, d, z, curl):
    hw, hd = w / 2, d / 2
    return [(-hw, -hd, z + curl), (0, -hd, z), (hw, -hd, z + curl), (hw, 0, z),
            (hw, hd, z + curl), (0, hd, z), (-hw, hd, z + curl), (-hw, 0, z)]

def hip_roof(b, cx, cy, z, w, d, h, mat=DARK_TILE, ridge=0.6, curl=0.18, ridge_beam=True):
    outer = [(x + cx, y + cy, zz) for (x, y, zz) in eave_loop(w, d, z, curl)]
    rw = w / 2 * ridge
    upper = [(cx - rw, cy, z + h), (cx + rw, cy, z + h)]
    faces = [(0, 1, 8), (1, 2, 9), (2, 3, 9), (3, 4, 9), (4, 5, 9), (5, 6, 8), (6, 7, 8), (7, 0, 8)]
    if rw > 1e-6:
        faces += [(1, 9, 8), (5, 8, 9)]
    _shell(b, outer + upper, faces, 8, mat)
    rt = 0.04 + 0.01 * h
    for ci, ui in ((0, 0), (6, 0), (2, 1), (4, 1)):
        rod(b, outer[ci], upper[ui], rt, RIDGE, lift=0.01)
    if ridge_beam:
        if rw > 1e-6:
            box(b, cx, cy, z + h - 0.05, rw * 2 + 0.2, 0.16, 0.16, RIDGE)
            box(b, cx - rw - 0.08, cy, z + h + 0.08, 0.18, 0.18, 0.2, RIDGE)
            box(b, cx + rw + 0.08, cy, z + h + 0.08, 0.18, 0.18, 0.2, RIDGE)
        else:
            prism(b, cx, cy, z + h - 0.05, 0.12, 0.45, FINIAL, n=6)

def skirt_roof(b, cx, cy, z, w, d, inset, rise, mat=DARK_TILE, curl=0.18):
    outer = [(x + cx, y + cy, zz) for (x, y, zz) in eave_loop(w, d, z, curl)]
    wi, di = w / 2 - inset, d / 2 - inset
    upper = [(cx - wi, cy - di, z + rise), (cx + wi, cy - di, z + rise),
             (cx + wi, cy + di, z + rise), (cx - wi, cy + di, z + rise)]
    faces = [(0, 1, 8), (1, 2, 9), (1, 9, 8), (2, 3, 9), (3, 4, 10), (3, 10, 9),
             (4, 5, 10), (5, 6, 11), (5, 11, 10), (6, 7, 11), (7, 0, 8), (7, 8, 11)]
    _shell(b, outer + upper, faces, 8, mat)
    for ci, ui in ((0, 0), (2, 1), (4, 2), (6, 3)):
        rod(b, outer[ci], upper[ui], 0.04, RIDGE, lift=0.01)

def poly_roof(b, cx, cy, z, r, h, n, mat=DARK_TILE, curl=0.16, finial=True, phase=0.0):
    """n 角攒尖顶：檐角翘起，中间下垂，顶上宝顶。"""
    pts = []
    for i in range(n):
        a0 = 2 * math.pi * i / n + phase
        a1 = 2 * math.pi * (i + 0.5) / n + phase
        pts.append((cx + r * math.cos(a0), cy + r * math.sin(a0), z + curl))
        rin = r * math.cos(math.pi / n)
        pts.append((cx + rin * math.cos(a1), cy + rin * math.sin(a1), z))
    m = 2 * n
    top = pts + [(cx, cy, z + h)]
    faces = [(i, (i + 1) % m, m) for i in range(m)]
    _shell(b, top, faces, m, mat)
    for i in range(n):
        rod(b, pts[2 * i], (cx, cy, z + h), 0.035, RIDGE, lift=0.01)
    if finial:
        prism(b, cx, cy, z + h - 0.05, 0.1, 0.4, FINIAL, n=6)

def rail(b, pts, z, step=0.7, closed=True, mat=GRANITE, post=0.28):
    n = len(pts)
    segs = range(n) if closed else range(n - 1)
    for i in segs:
        (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % n]
        L = math.hypot(x1 - x0, y1 - y0)
        k = max(1, int(L / step))
        for j in range(k + 1):
            t = j / k
            box(b, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, z, 0.09, 0.09, post, mat)
        rod(b, (x0, y0, z + post * 0.75), (x1, y1, z + post * 0.75), 0.035, mat)

def stairs(b, cx, cy, z0, w, h, steps=3, dir=-1):
    for i in range(steps):
        hh = h * (steps - i) / steps
        box(b, cx, cy + dir * (0.22 * i + 0.11), z0, w, 0.24, hh, GRANITE)
# ----------------------------------------------------------------------------- 噪声 / 地形函数
_PTAB = list(range(256)); random.shuffle(_PTAB); _PTAB = _PTAB + _PTAB
def _h(i, j):
    return _PTAB[(_PTAB[i & 255] + j) & 255] / 255.0
def vnoise(x, y):
    xi, yi = math.floor(x), math.floor(y)
    fx, fy = x - xi, y - yi
    u, v = fx * fx * (3 - 2 * fx), fy * fy * (3 - 2 * fy)
    a, b2, c, d = _h(xi, yi), _h(xi + 1, yi), _h(xi, yi + 1), _h(xi + 1, yi + 1)
    return (a * (1 - u) + b2 * u) * (1 - v) + (c * (1 - u) + d * u) * v
def fbm(x, y, octaves=4):
    s, amp, f, total = 0.0, 1.0, 1.0, 0.0
    for _ in range(octaves):
        s += amp * vnoise(x * f, y * f); total += amp
        amp *= 0.5; f *= 2.0
    return s / total
def smooth01(t):
    t = max(0.0, min(1.0, t))
    return t * t * (3 - 2 * t)
def smin(a, b, k=7.0):
    return -k * math.log(math.exp(-a / k) + math.exp(-b / k))
def dang(a, b):
    return (a - b + math.pi) % (2 * math.pi) - math.pi

# 长江：河道中心线（西南 → 东北，微弯），半宽 RIVER_HW；lake_depth 名字沿用（>0 在水中）
RIVER = [(-52.0, -110.0), (-42.0, -62.0), (-30.0, -24.0), (-16.0, 12.0), (-4.0, 48.0), (6.0, 110.0)]
RIVER_HW = 21.0
def _seg_dist(px, py, ax, ay, bx, by):
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy
    t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / L2))
    return math.hypot(px - (ax + vx * t), py - (ay + vy * t))
def river_dist(x, y):
    return min(_seg_dist(x, y, RIVER[i][0], RIVER[i][1], RIVER[i + 1][0], RIVER[i + 1][1]) for i in range(len(RIVER) - 1))
def lake_depth(x, y):
    hw = RIVER_HW * (1 + 0.08 * math.sin(y * 0.05 + 1.0))
    return hw - river_dist(x, y)

# 山体：(cx, cy, H, rx, ry, rot)
HILLS = [(32, -2, 16.0, 50, 13, 0.08), (22, -6, 4.0, 14, 9, 0.0),          # 蛇山（黄鹤楼所在的长岭）
         (68, 4, 4.5, 16, 8, 0.15),
         (-78, 12, 5.0, 20, 9, 0.35),         # 龟山（对岸）
         (-94, 40, 11, 22, 30, 0.2), (-98, -40, 9, 20, 30, 0.0),   # 远山（被岛缘切开）
         (76, 58, 8, 26, 18, 0.3), (70, -68, 6, 26, 14, 0.2), (-66, 72, 7, 24, 12, 0.1)]
PLATEAUS = [(12.0, -8.0, 22.0, 9.6)]          # 黄鹤楼台地：(cx, cy, r, z)

def hill_h(x, y):
    acc = 0.0
    for (cx, cy, H, rx, ry, rot) in HILLS:
        c, s = math.cos(rot), math.sin(rot)
        ux, uy = (x - cx) * c + (y - cy) * s, -(x - cx) * s + (y - cy) * c
        e = (ux / rx) ** 2 + (uy / ry) ** 2
        if e < 1:
            acc += (H * (1 - e) ** 1.35) ** 4
    if acc <= 0:
        return 0.0
    z = acc ** 0.25
    z *= 0.78 + 0.45 * fbm(x * 0.07 + 3, y * 0.07 + 9, 4)
    z += min(z, 3.0) * 0.35 * (fbm(x * 0.22 + 7, y * 0.22, 3) - 0.5)
    return max(0.0, z)

def terrain(x, y):
    d = lake_depth(x, y)
    bed = -0.45 - 1.8 * smooth01(d / 8.0) + 0.15 * (fbm(x * 0.15, y * 0.15, 3) - 0.5)
    land = 0.30 + 0.5 * fbm(x * 0.05 + 1, y * 0.05 + 5, 3) * smooth01(-d / 5.0)
    land += 0.35 * smooth01((-d - 1.0) / 4.0) * (1 - smooth01((-d - 8.0) / 10.0))   # 江堤
    land += hill_h(x, y) * smooth01(-d / 4.0)
    for (cx, cy, r, zf) in PLATEAUS:
        w = smooth01((r - math.hypot(x - cx, y - cy)) / 10.0)
        if w > 0:
            land = land * (1 - w) + max(land, zf) * w
    if d > 1.0:
        return bed, 'water'
    if d < -1.0:
        return land, 'land'
    t = smooth01((d + 1.0) / 2.0)   # 岸线过渡
    # 江底和岸坡两种材质的分界放在水面以下（d > 0.9）：分界线是沿网格的锯齿，露在水面上很难看
    return land * (1 - t) + (-0.2) * t, ('water' if d > 0.9 else 'land')

def ground(x, y):
    return terrain(x, y)[0]

# ----------------------------------------------------------------------------- 黄鹤楼脚下的石矶（黄鹄矶）
# 原来楼的基座立在 ground(楼心) = 12.7 的高度，而周围的台地只有 9.6，西北角下面干脆是江面：石台整个悬空。
# 这里把山补实成一座临江的石矶：山顶是放石台的平地，四周是岩壁，东面接蛇山的地方削成缓坡，南面留给三层石砌台地。
# 只改地形网格的高度（terrain_geo），terrain() / ground() 一个字不动：种树、建房的判断都用它们，
# 判断不变，随机数的消耗就不变，别处的树和房子才不会跟着变。摆放高度一律用 surface()。
TOWER = (12.0, -6.0)
TOWER_Z = ground(*TOWER)
TIER_A = TOWER_Z + 0.02                 # 山顶广场的地面
TIER_B, TIER_C = TIER_A - 4.0, TIER_A - 8.0   # 南面两层台地
HILL_BOX = (-3.9, 27.9, -21.9, 9.9)     # 山顶挡墙的外皮（广场石板 31 × 31，四周各出 0.4）
TIER_X = (1.6, 22.4)                    # 南面台地的东西范围（西端再往西就是大桥引桥）
TIER_Y = (-25.9, -29.9)                 # 台地 B、C 的南沿
def tower_sd(x, y):
    """到山顶挡墙外皮的距离：墙内为负。"""
    X0, X1, Y0, Y1 = HILL_BOX
    ax, ay = max(X0 - x, x - X1), max(Y0 - y, y - Y1)
    if ax <= 0 and ay <= 0:
        return max(ax, ay)
    return math.hypot(max(ax, 0.0), max(ay, 0.0))
def terrain_geo(x, y):
    """地形网格实际用的高度：terrain() 加上石矶的塑形。"""
    z, k = terrain(x, y)
    d = tower_sd(x, y)
    if d > 9.0:
        return z, k
    if d <= -0.6:
        return TIER_A - 0.3, 'land'                              # 广场石板下面
    X0, X1, Y0, Y1 = HILL_BOX
    n = fbm(x * 0.35 + 11.0, y * 0.35 + 3.0, 3) - 0.5
    g = d - 0.9 + (0.9 * n + 0.22 * math.sin(2.6 * d + 9.0 * n)) * smooth01((d - 0.3) / 1.0)
    fill = (TIER_A - 2.6) - 4.0 * max(0.0, g)                    # 岩壁：墙脚以下很陡地落下去，带一点错落
    if fill < 0.4:                                               # 崖脚的一圈乱石滩，伸进水里
        fill = 0.4 - 0.5 * (0.4 - fill) / 4.0
        if fill < -0.4:
            fill = -99.0
    cut = TIER_A - 0.3 + 1.1 * max(0.0, d)                       # 东面蛇山比广场高：削成坡
    z2 = min(max(z, fill), cut)
    if TIER_X[0] < x < TIER_X[1] and y < Y0 + 0.6:               # 南面的石砌台地：地形压在砌体里面
        if y > TIER_Y[0]:
            z2 = min(z2, TIER_B - 0.3)
        elif y > TIER_Y[1]:
            z2 = min(z2, TIER_C - 0.3)
        else:
            z2 = z
    if abs(z2 - z) < 1e-9:
        return z, k
    return z2, ('land' if z2 >= -0.25 else k)
def surface(x, y):
    return terrain_geo(x, y)[0]

# ----------------------------------------------------------------------------- 岛屿地形 + 切面 + 江面
ISL = (-104.0, -84.0, 86.0, 80.0)
E_SUP = 0.6
GSTEP = 0.75 if WEB else 0.5              # 地形网格的格距（网页版放粗一档）；crag() 也要用它算出网格真正的表面
def isl_rho(x, y):
    x0, y0, x1, y1 = ISL
    cx, cy, hw, hd = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    return ((abs(x - cx) / hw) ** (2 / E_SUP) + (abs(y - cy) / hd) ** (2 / E_SUP)) ** (E_SUP / 2), cx, cy

def _clipped_grid(x0, y0, x1, y1, step, zfn, rho_max=1.0):
    """按岛轮廓裁剪的规则网格：轮廓外的顶点拉回边界。返回 (verts, kinds, faces)。"""
    nx, ny = int(math.ceil((x1 - x0) / step)) + 1, int(math.ceil((y1 - y0) / step)) + 1
    sx, sy = (x1 - x0) / (nx - 1), (y1 - y0) / (ny - 1)
    verts, kinds, inside = [], [], []
    for j in range(ny):
        for i in range(nx):
            x, y = x0 + i * sx, y0 + j * sy
            rho, cx, cy = isl_rho(x, y)
            ins = rho <= rho_max
            if not ins:
                x, y = cx + (x - cx) / rho * rho_max, cy + (y - cy) / rho * rho_max
            z, k = zfn(x, y)
            verts.append((x, y, z)); kinds.append(k); inside.append(ins)
    faces = []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i; bq = a + 1; c = a + nx + 1; d = a + nx
            if inside[a] or inside[bq] or inside[c] or inside[d]:
                faces.append((a, bq, c, d))
    return verts, kinds, faces

def island():
    t0 = time.time()
    b = B("Island")
    x0, y0, x1, y1 = ISL
    gstep = GSTEP
    verts, kinds, faces = _clipped_grid(x0, y0, x1, y1, gstep, terrain_geo)
    off = len(b.v)
    b.v.extend(verts)
    for f in faces:
        m = LAKEBED if any(kinds[q] == 'water' for q in f) else TERRAIN
        if m is TERRAIN:
            zs = [verts[q][2] for q in f]
            if max(zs) - min(zs) > 0.9 * gstep and all(-0.7 < tower_sd(verts[q][0], verts[q][1]) < 7.5 for q in f):
                m = CLIFF                                        # 石矶的陡面用岩石材质
        b.f.append(tuple(i + off for i in f)); b.m.append(b.mi(m)); b.uv.append(None)
    # 切面环
    cx, cy, hw, hd = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    N = 360
    ph = [random.uniform(0, 6.28) for _ in range(5)]
    def profile(a):
        return (0.5 * math.sin(3 * a + ph[0]) + 0.3 * math.sin(7 * a + ph[1]) + 0.22 * math.sin(13 * a + ph[2])
                + 0.14 * math.sin(23 * a + ph[3]) + 0.1 * math.sin(41 * a + ph[4]))
    def base_xy(a):
        c, s = math.cos(a), math.sin(a)
        return math.copysign(abs(c) ** E_SUP, c) * hw, math.copysign(abs(s) ** E_SUP, s) * hd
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
        top.append((cx + x, cy + y, ground(cx + x, cy + y) + 0.02))
    rings = [top, ring(1.0, -3.0, 0.03, 0.012, 0.4), ring(0.995, -6.5, 0.05, 0.02, 0.7), ring(0.985, -11.0, 0.065, 0.025, 0.8),
             ring(0.965, -15.5, 0.075, 0.03, 0.8), ring(0.93, -20.0, 0.085, 0.03, 0.8), ring(0.87, -24.0, 0.095, 0.03, 0.8),
             ring(0.76, -27.5, 0.1, 0.03, 0.6), ring(0.55, -30.5, 0.1, 0.03, 0.4), ring(0.3, -32.5, 0.1, 0.02, 0.3)]
    v, f = [], []
    for r in rings:
        v.extend(r)
    R = len(rings)
    for k in range(R - 1):
        for i in range(N):
            j = (i + 1) % N
            f.append((k * N + i, k * N + j, (k + 1) * N + j, (k + 1) * N + i))
    v.append((cx, cy, -33.5)); apex = len(v) - 1
    for i in range(N):
        j = (i + 1) % N
        f.append(((R - 1) * N + j, (R - 1) * N + i, apex))
    b.add(v, f, EARTH)
    ob = b.build(smooth=True)
    me = ob.data
    earth_idx = me.materials.find(EARTH.name)
    for poly in me.polygons:
        if poly.material_index == earth_idx:
            poly.use_smooth = False
    # 江面：按岛轮廓裁剪的网格（河道两端延伸到岛缘切面）
    w = B("Water")
    wv, _, wf = _clipped_grid(-82.0, -100.0, 46.0, 100.0, 2.0, lambda x, y: (0.0, 'w'), rho_max=0.995)
    w.add(wv, wf, WATER)
    wob = w.build()
    _dat = wob.data.attributes.new("depth", 'FLOAT', 'POINT')       # 离岸多远（江水材质用它把近岸的水调黄）
    for i, vtx in enumerate(wob.data.vertices):
        _dat.data[i].value = lake_depth(vtx.co.x, vtx.co.y)
    # 网页版的江面（src/diorama/LakeSurface.js）读顶点色：R = 近岸程度，G = 水深程度。
    # R 最大只到 0.45：那个着色器在 R 更大时会让近岸变透、起白沫，浑浊的江水不要
    _sh = wob.data.attributes.new(name="shore", type='FLOAT_COLOR', domain='POINT')
    for i, vtx in enumerate(wob.data.vertices):
        d = lake_depth(vtx.co.x, vtx.co.y)
        _sh.data[i].color = (0.45 * (1.0 - smooth01(d / 4.0)), smooth01(d / 12.0), 0.0, 1.0)
    try:
        wob.data.attributes.active_color = _sh
    except Exception:
        pass
    print(f"[yc] island grid faces={len(faces)} in {time.time() - t0:.1f}s")


# ----------------------------------------------------------------------------- 植被（实例化）
KEEP = []   # (x, y, r) 禁止种树的区域
BLOCKS = []      # 已建的街区（老城、现代城区）：grow_quarters() 从它们往外补新街区
NEW_ZONES = []   # 新补街区的范围 (x0, y0, x1, y1)：这里不再种树（no_plant），不登记 keep()，免得改动后面的随机数
PLANT_REG = []   # 已种的树 (x, y, 物体或 PLANTS 下标)：新街区落下来时把压在下面的树拿掉
PATHS = []       # 山径的折线：新街区不压山径
def keep(x, y, r):
    KEEP.append((x, y, r))
def blocked(x, y):
    return any(math.hypot(x - kx, y - ky) < kr for (kx, ky, kr) in KEEP)

def icosphere(cx, cy, cz, r, sub=2, squash=0.85, jit=0.08):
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
    out = [(x * r * random.uniform(1 - jit, 1 + jit) + cx, y * r * random.uniform(1 - jit, 1 + jit) + cy,
            z * r * squash * random.uniform(1 - jit, 1 + jit) + cz) for (x, y, z) in v]
    return out, f

def mesh_round_tree():
    b = B("TreeV")
    th = random.uniform(0.5, 0.7)
    prism(b, 0, 0, -0.1, 0.09, th + 0.6, TRUNK, n=6)
    R = random.uniform(0.55, 0.7)
    v, f = icosphere(0, 0, th + 0.65, R * 0.9, sub=2, squash=0.8)
    b.add(v, f, LEAF)
    for i in range(random.choice([7, 8, 10])):
        a = random.uniform(0, 2 * math.pi)
        rr = random.uniform(0.25, 0.6)
        r = random.uniform(0.25, 0.4)
        v, f = icosphere(rr * math.cos(a), rr * math.sin(a), th + random.uniform(0.3, 0.95) + r * 0.4, r, sub=2)
        b.add(v, f, LEAF)
    return b.build(smooth=True)

def mesh_willow():
    b = B("WillowV")
    lean = random.uniform(-0.08, 0.08)
    prism(b, 0, 0, -0.1, 0.07, 0.75, TRUNK, n=6)
    v, f = icosphere(lean, 0, 1.15, 0.52, sub=2, squash=1.15)
    b.add(v, f, WILLOW)
    for i in range(random.choice([9, 10, 12])):
        a = 2 * math.pi * i / 10 + random.uniform(-0.2, 0.2)
        r0 = random.uniform(0.38, 0.5)
        top = (lean + r0 * math.cos(a), r0 * math.sin(a), random.uniform(1.0, 1.25))
        bot = (lean + (r0 + 0.12) * math.cos(a), (r0 + 0.12) * math.sin(a), random.uniform(0.15, 0.45))
        n = 5
        vv = [(top[0] + 0.11 * math.cos(2 * math.pi * k / n), top[1] + 0.11 * math.sin(2 * math.pi * k / n), top[2]) for k in range(n)]
        vv += [(bot[0] + 0.03 * math.cos(2 * math.pi * k / n), bot[1] + 0.03 * math.sin(2 * math.pi * k / n), bot[2]) for k in range(n)]
        ff = [(k, (k + 1) % n, n + (k + 1) % n, n + k) for k in range(n)] + [tuple(range(n, 2 * n)), tuple(reversed(range(n)))]
        b.add(vv, ff, WILLOW)
    return b.build(smooth=True)

def mesh_pine():
    b = B("PineV")
    prism(b, 0, 0, -0.1, 0.07, 0.6, TRUNK, n=5)
    z, r = 0.35, random.uniform(0.42, 0.52)
    for i in range(3):
        cone(b, 0, 0, z, r, r * 0.18, 0.55 - 0.05 * i, PINE, n=7, phase=random.uniform(0, 1), uv=False)
        z += 0.32; r *= 0.74
    return b.build(smooth=True)

def mesh_peach():
    b = B("PeachV")
    prism(b, 0, 0, -0.1, 0.06, 0.6, TRUNK, n=5)
    v, f = icosphere(0, 0, 0.85, 0.42, sub=2, squash=0.85)
    b.add(v, f, PEACH)
    for i in range(5):
        a = random.uniform(0, 2 * math.pi)
        v, f = icosphere(0.3 * math.cos(a), 0.3 * math.sin(a), random.uniform(0.7, 1.0), random.uniform(0.2, 0.3), sub=1)
        b.add(v, f, PEACH)
    return b.build(smooth=True)

def mesh_bush():
    b = B("BushV")
    for i in range(3):
        v, f = icosphere(random.uniform(-0.15, 0.15), random.uniform(-0.15, 0.15), 0.12, random.uniform(0.2, 0.3), sub=1, squash=0.7)
        b.add(v, f, LEAF)
    return b.build(smooth=True)

# 树木模型库：Poly Haven CC0 扫描模型（assets/polyhaven/models/，见 README），按种类归一化高度后实例化
VARIANTS = {}      # kind -> [(mesh, height, zmin)]
TREE_H = {"tree": 1.6, "willow": 1.45, "pine": 2.2, "peach": 1.1, "bush": 0.42, "maple": 1.4, "ginkgo": 1.6}
PH_DIR = os.path.normpath(os.path.join(HERE, "..", "assets", "polyhaven", "models"))
LIB_TREES = {
    "tree": [("island_tree_01", "island_tree_01_LOD1"), ("island_tree_02", "island_tree_02_LOD1"), ("island_tree_03", "island_tree_03_LOD1")],
    "willow": [("tree_small_02", "tree_small_02_LOD1")],
    "pine": [("fir_sapling_medium", "fir_sapling_medium_a_LOD1"), ("fir_sapling_medium", "fir_sapling_medium_b_LOD1"),
             ("fir_sapling_medium", "fir_sapling_medium_c_LOD1")],
    "peach": [("tree_small_02", "tree_small_02_LOD1")],
    "bush": [("shrub_01", "shrub_01_a_LOD1"), ("shrub_01", "shrub_01_b_LOD1"), ("shrub_03", "shrub_03_a_LOD1"), ("shrub_03", "shrub_03_b_LOD1")],
    "maple": [("island_tree_02", "island_tree_02_LOD1"), ("island_tree_03", "island_tree_03_LOD1")],
    "ginkgo": [("island_tree_01", "island_tree_01_LOD1"), ("island_tree_02", "island_tree_02_LOD1")],
}
TINTS = {"peach": ((0.96, 0.62, 0.72), 0.7), "maple": ((0.74, 0.16, 0.08), 0.78), "ginkgo": ((0.96, 0.72, 0.16), 0.8)}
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

def tint_leaf_material(mat, pink=False, tint=None):
    """把素材库的叶片材质重建成简单的 Principled：贴图颜色 + alpha 镂空 + 逐棵随机色相/明度。
    原材质带半透明叠加（Translucent/节点组），大片 LOD 叶片卡在阳光下会发白。"""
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
    # 扫描贴图的叶色反照率很低，远景会成一团黑；与明亮的绿色混合后才有阳光下的林冠感
    if tint is not None:
        col = mix_rgb(nt, col, rgb(nt, tint[0]), tint[1], 'MIX')
    elif pink:
        col = mix_rgb(nt, col, rgb(nt, (0.96, 0.62, 0.72)), 0.7, 'MIX')
    elif 'fir' in mat.name or 'twigs' in mat.name:
        col = mix_rgb(nt, col, rgb(nt, (0.30, 0.60, 0.20)), 0.65, 'MIX')
    elif 'tree_small' in mat.name:
        col = mix_rgb(nt, col, rgb(nt, (0.44, 0.62, 0.22)), 0.55, 'MIX')
    else:
        col = mix_rgb(nt, col, rgb(nt, (0.27, 0.54, 0.19)), 0.55, 'MIX')
    nt.links.new(col, p.inputs["Base Color"])
    nt.links.new(alpha.outputs["Color"] if alpha is not None else diff.outputs["Alpha"], p.inputs["Alpha"])
    nt.links.new(p.outputs["BSDF"], out.inputs["Surface"])

def is_leaf_mat(name):
    n = name.lower()
    return ('leaves' in n or 'twigs' in n or 'shrub' in n
            or ('branches' in n and ('island_tree' in n or 'tree_small' in n)))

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
                        m2 = m.copy(); tint_leaf_material(m2, tint=TINTS[kind]); add_fog(m2); me.materials[i] = m2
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
                    add_fog(m)
    print("[yc] tree library:", {k: [(round(h, 2)) for (_, h, _) in v] for k, v in VARIANTS.items()})

N_PLANTS = 0
GOOSE_POND = (35.0, -24.5, 3.6)      # 鹅池的位置和不种树的半径（原来贴着陡坡，池台像盘子一样架在坡上）

# 长江大桥的轴线（东岸端 → 西岸端）。种树、建房都要避让，所以放在全局
BRIDGE_P0, BRIDGE_P1 = (-2.0, -31.0), (-66.0, -6.0)
BRIDGE_LAND = 30.0                    # 引桥落地点离轴线两端的距离
def bridge_so(x, y):
    """点 (x, y) 沿大桥轴线的位置 s（从东岸端起算）和横向偏移 off。"""
    (x0, y0), (x1, y1) = BRIDGE_P0, BRIDGE_P1
    L = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / L, (y1 - y0) / L
    return (x - x0) * dx + (y - y0) * dy, -(x - x0) * dy + (y - y0) * dx
_BL = None
def bridge_layout():
    """沿轴线找两岸的水边，定出桥头堡的位置（cE、cW）和滨江路从引桥下穿过的位置（rE、rW）。"""
    global _BL
    if _BL is None:
        (x0, y0), (x1, y1) = BRIDGE_P0, BRIDGE_P1
        L = math.hypot(x1 - x0, y1 - y0)
        dx, dy = (x1 - x0) / L, (y1 - y0) / L
        ss = [i * 0.05 for i in range(int(L / 0.05) + 1)]
        dd = [lake_depth(x0 + dx * s, y0 + dy * s) for s in ss]
        wet = [s for s, d in zip(ss, dd) if d > 0.0]
        sE, sW = wet[0], wet[-1]
        rE = max(s for s, d in zip(ss, dd) if s < sE and d < -4.5)
        rW = min(s for s, d in zip(ss, dd) if s > sW and d < -4.5)
        _BL = {"L": L, "sE": sE, "sW": sW, "rE": rE, "rW": rW, "cE": rE + 2.8, "cW": rW - 2.8}
    return _BL
def no_plant(x, y):
    """不种树的地方：鹅池、桥头堡、引桥和引桥落地后的大道。"""
    if math.hypot(x - GOOSE_POND[0], y - GOOSE_POND[1]) < GOOSE_POND[2]:   # 鹅池
        return True
    s, off = bridge_so(x, y)
    g = bridge_layout()
    if abs(off) < 3.7 and (abs(s - g["cE"]) < 1.6 or abs(s - g["cW"]) < 1.6):
        return True
    if abs(off) < 2.1 and (-51.5 < s < g["cE"] or g["cW"] < s < g["L"] + 48.0):
        return True
    if any(z[0] < x < z[2] and z[1] < y < z[3] for z in NEW_ZONES):
        return True
    # 石矶的岩壁和南面的台地、前场：这里的树由 tower_hill() 自己摆
    return tower_sd(x, y) < 4.6 or (TIER_X[0] - 1.0 < x < TIER_X[1] + 1.0 and -34.6 < y < HILL_BOX[2])
def near_bridge(x, y):
    """街区中心离引桥太近（房子会压在桥下）。"""
    s, off = bridge_so(x, y)
    return abs(off) < 6.5 and -53.0 < s < bridge_layout()["L"] + 42.0
def under_bridge(x, y):
    """滨江路从引桥第一孔下面穿过的那一小段。"""
    s, off = bridge_so(x, y)
    g = bridge_layout()
    return abs(off) < 4.4 and (abs(s - g["rE"]) < 1.4 or abs(s - g["rW"]) < 1.4)
MUTE = [False]                        # True 时 plant() / house() 只消耗随机数、登记避让范围，不出几何

def plant(kind, x, y, s=1.0, z=None, force=False):
    global N_PLANTS
    if isl_rho(x, y)[0] > 0.975:   # 岛缘之外不种树（避免悬空）
        return None
    if not force and (MUTE[0] or no_plant(x, y)):
        # 这些地方不种树；照常消耗随机数，别处的树才不会跟着变
        if WEB:
            random.uniform(0.9, 1.1); random.randrange(len(LIB_TREES[kind])); random.uniform(0, 6.28)
        else:
            random.choice(VARIANTS[kind]); random.uniform(0.9, 1.1); random.uniform(0.9, 1.1); random.uniform(0, 6.28)
        return None
    if z is None:
        z = surface(x, y) - 0.03
    if WEB:
        hh = s * TREE_H[kind] * random.uniform(0.9, 1.1)
        PLANTS.append([kind, random.randrange(len(LIB_TREES[kind])), round(x, 2), round(y, 2), round(z + 0.03, 2), round(hh, 2), round(random.uniform(0, 6.28), 2)])
        PLANT_REG.append((x, y, len(PLANTS) - 1))
        N_PLANTS += 1
        return None
    me, h, z0 = random.choice(VARIANTS[kind])
    k = s * TREE_H[kind] / h
    ob = bpy.data.objects.new(kind, me)
    ob.scale = (k * random.uniform(0.9, 1.1), k * random.uniform(0.9, 1.1), k)
    ob.location = (x, y, z - z0 * k)
    ob.rotation_euler = (0, 0, random.uniform(0, 6.28))
    COL.objects.link(ob)
    PLANT_REG.append((x, y, ob))
    N_PLANTS += 1
    return ob

def lotus_patch(cx, cy, R, n, b=None):
    own = b is None
    if own:
        b = B("Lotus")
    for _ in range(n):
        a, rr = random.uniform(0, 6.28), R * math.sqrt(random.random())
        x, y = cx + rr * math.cos(a), cy + rr * math.sin(a)
        if lake_depth(x, y) < 0.8 and island_z(x, y) != (-0.45, 'water'):
            continue
        z = 0.03 + random.random() ** 2 * 0.22
        disc(b, x, y, z, random.uniform(0.3, 0.5), LOTUS_LEAF, n=9,
             tilt=(random.uniform(-0.3, 0.3), random.uniform(-0.3, 0.3)), dip=0.04)
        if z > 0.1:
            prism(b, x, y, 0.0, 0.025, z, TRUNK, n=4)
        if random.random() < 0.1:
            prism(b, x + 0.15, y, 0.0, 0.02, 0.4, TRUNK, n=4)
            v, f = icosphere(x + 0.15, y, 0.45, 0.11, sub=1, squash=1.3)
            b.add(v, f, LOTUS_FLOWER)
    if own:
        b.build(smooth=True)

# ----------------------------------------------------------------------------- 堤 / 桥
def polyline(pts):
    seg, acc = [], 0.0
    for i in range(len(pts) - 1):
        L = math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
        seg.append((acc, L)); acc += L
    def P(s):
        s = max(0.0, min(acc, s))
        for i, (s0, L) in enumerate(seg):
            if s <= s0 + L or i == len(seg) - 1:
                t = (s - s0) / L
                (xa, ya), (xb, yb) = pts[i], pts[i + 1]
                return xa + (xb - xa) * t, ya + (yb - ya) * t, (xb - xa) / L, (yb - ya) / L
    return P, acc

def dike(b, P, sa, sb, width, zt, path=True, path_mat=STONE):
    n = max(1, int((sb - sa) / 1.0))
    ss = [sa + (sb - sa) * i / n for i in range(n + 1)]
    hw, pw = width / 2, width * 0.22
    rows = []
    for s in ss:
        x, y, dx, dy = P(s)
        nx, ny = -dy, dx
        rows.append([(x + nx * (hw + 1.0), y + ny * (hw + 1.0), -0.9), (x + nx * hw, y + ny * hw, zt),
                     (x + nx * pw, y + ny * pw, zt), (x - nx * pw, y - ny * pw, zt),
                     (x - nx * hw, y - ny * hw, zt), (x - nx * (hw + 1.0), y - ny * (hw + 1.0), -0.9)])
    verts = [p for r in rows for p in r]
    k = 6
    for i in range(len(rows) - 1):
        o, q = i * k, (i + 1) * k
        b.add(verts, [(o + 0, o + 1, q + 1, q + 0)], GRANITE)
        b.add(verts, [(o + 1, o + 2, q + 2, q + 1)], LAWN)
        b.add(verts, [(o + 2, o + 3, q + 3, q + 2)], path_mat if path else LAWN)
        b.add(verts, [(o + 3, o + 4, q + 4, q + 3)], LAWN)
        b.add(verts, [(o + 4, o + 5, q + 5, q + 4)], GRANITE)
    b.add(verts, [(0, 1, 2, 3, 4, 5)], GRANITE)
    o = (len(rows) - 1) * k
    b.add(verts, [(o + 5, o + 4, o + 3, o + 2, o + 1, o + 0)], GRANITE)

def arch_bridge(b, p0, p1, w, zt, rise, big=False):
    x0, y0 = p0; x1, y1 = p1
    L = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / L, (y1 - y0) / L
    nx, ny = -dy, dx
    M = 18
    rows, tops = [], []
    for i in range(M + 1):
        t = i / M
        u = 2 * t - 1
        x, y = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
        ztop = zt + rise * (1 - u * u) ** 1.1
        k = 0.8
        if abs(u) < k:
            zbot = -0.45 + (ztop - 0.38 + 0.45) * math.sqrt(1 - (u / k) ** 2)
        else:
            zbot = -0.9
        hw = w / 2
        rows.append([(x + nx * hw, y + ny * hw, ztop), (x - nx * hw, y - ny * hw, ztop),
                     (x - nx * hw, y - ny * hw, zbot), (x + nx * hw, y + ny * hw, zbot)])
        tops.append(((x + nx * (hw - 0.08), y + ny * (hw - 0.08), ztop), (x - nx * (hw - 0.08), y - ny * (hw - 0.08), ztop)))
    verts = [p for r in rows for p in r]
    for i in range(M):
        o, q = i * 4, (i + 1) * 4
        b.add(verts, [(o + 0, o + 1, q + 1, q + 0)], STONE)
        b.add(verts, [(o + 1, o + 2, q + 2, q + 1)], GRANITE)
        b.add(verts, [(o + 2, o + 3, q + 3, q + 2)], GRANITE)
        b.add(verts, [(o + 3, o + 0, q + 0, q + 3)], GRANITE)
    b.add(verts, [(0, 3, 2, 1)], GRANITE)
    o = M * 4
    b.add(verts, [(o + 0, o + 1, o + 2, o + 3)], GRANITE)
    post = 0.3 if big else 0.24
    for side in (0, 1):
        pts = [tops[i][side] for i in range(0, M + 1, 2)]
        for p in pts:
            box(b, p[0], p[1], p[2], 0.09, 0.09, post, GRANITE)
        for i in range(len(pts) - 1):
            rod(b, (pts[i][0], pts[i][1], pts[i][2] + post * 0.75), (pts[i + 1][0], pts[i + 1][1], pts[i + 1][2] + post * 0.75), 0.035, GRANITE)

def causeway(name, pts, width, bridges, zt=0.36, tree_step=3.2, willow_s=(1.5, 1.9), peach=True):
    P, L = polyline(pts)
    b = B(name)
    cuts = sorted(bridges)
    spans, s = [], 0.0
    for (s0, s1, rise) in cuts:
        spans.append((s, s0)); s = s1
    spans.append((s, L))
    for (sa, sb) in spans:
        if sb - sa > 0.5:
            dike(b, P, sa, sb, width, zt)
    for (s0, s1, rise) in cuts:
        xa, ya, _, _ = P(s0 - 0.3); xb, yb, _, _ = P(s1 + 0.3)
        arch_bridge(b, (xa, ya), (xb, yb), width * 0.8, zt, rise, big=rise > 1.0)
        keep((xa + xb) / 2, (ya + yb) / 2, (s1 - s0) / 2 + 1.5)
    b.build()
    s, k = 1.6, 0
    while s < L - 1.0:
        in_gap = any(s0 - 1.2 < s < s1 + 1.2 for (s0, s1, _) in cuts)
        if not in_gap:
            x, y, dx, dy = P(s)
            nx, ny = -dy, dx
            side = 1 if k % 2 == 0 else -1
            off = width / 2 - 0.3
            if peach and k % 3 == 1:
                plant("peach", x + nx * off * side, y + ny * off * side, random.uniform(1.1, 1.4), z=zt - 0.05)
            else:
                plant("willow", x + nx * off * side, y + ny * off * side, random.uniform(*willow_s), z=zt - 0.05)
            if random.random() < 0.35:
                plant("bush", x - nx * off * side, y - ny * off * side, random.uniform(0.7, 1.0), z=zt - 0.05)
        s += tree_step * random.uniform(0.8, 1.2); k += 1
    return P, L

def zigzag(b, pts, w=0.45, z=0.28):
    """九曲桥：折线石板桥。"""
    for i in range(len(pts) - 1):
        (x0, y0), (x1, y1) = pts[i], pts[i + 1]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        if abs(x1 - x0) > abs(y1 - y0):
            box(b, cx, cy, z, abs(x1 - x0) + w, w, 0.08, STONE)
        else:
            box(b, cx, cy, z, w, abs(y1 - y0) + w, 0.08, STONE)
        box(b, x0, y0, z - 0.6, 0.18, 0.18, 0.6, GRANITE)
    for (x, y) in pts:
        box(b, x, y, z + 0.08, 0.07, 0.07, 0.18, GRANITE)

# ----------------------------------------------------------------------------- 江南建筑
def base_z(cx, cy, w, d):
    return max(ground(cx + sx * w / 2, cy + sy * d / 2) for sx in (-1, 1) for sy in (-1, 1)) - 0.06

def goose_pond(b, cx, cy, R=3.0):
    """鹅池：坐在坡脚的平地上，石砌池沿略高出地面，水面低于池沿；池边叠石，水里几片荷叶，池畔立一块"鹅"字碑。
    用独立的随机序列，不扰动别处的种植。"""
    st = random.getstate(); random.seed(905)
    hs = [ground(cx + R * math.cos(k * math.pi / 4), cy + R * math.sin(k * math.pi / 4)) for k in range(8)]
    z = max(hs)
    print(f"[yc] goose pond at ({cx}, {cy}): ground {min(hs):.2f}..{max(hs):.2f}, blocked={blocked(cx, cy)}")
    n = 28
    ring = lambda r, zz: [(cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n), zz) for i in range(n)]
    ri, top = R - 0.42, z + 0.24
    v = ring(R, z - 0.5) + ring(R, top) + ring(ri, top) + ring(ri, z - 0.1)
    f = []
    for i in range(n):
        j = (i + 1) % n
        f += [(i, j, n + j, n + i), (n + i, n + j, 2 * n + j, 2 * n + i), (2 * n + i, 2 * n + j, 3 * n + j, 3 * n + i)]
    b.add(v, f, GRANITE)
    b.add(ring(ri, z + 0.10), [tuple(range(n))], POND)
    for k in range(15):                                                    # 池沿上的叠石，朝亭子的一侧留口
        a = 2 * math.pi * (k + random.uniform(-0.3, 0.3)) / 15
        if math.cos(a - 2.2) > 0.8:                                        # 西北朝山径的一侧
            continue
        r = random.uniform(0.26, 0.6)
        rr = R - 0.18 + random.uniform(-0.08, 0.22)
        v, f = icosphere(cx + rr * math.cos(a), cy + rr * math.sin(a), top + r * 0.2, r, sub=2, squash=random.uniform(0.6, 1.0), jit=0.2)
        b.add(v, f, GRANITE)
    for k in range(7):                                                     # 荷叶
        a, rr = random.uniform(0, 6.28), (ri - 0.55) * math.sqrt(random.random())
        disc(b, cx + rr * math.cos(a), cy + rr * math.sin(a), z + 0.115 + 0.004 * k, random.uniform(0.22, 0.36), LOTUS_LEAF, n=9)
    sx, sy = cx + 2.6, cy + 3.0                                            # "鹅"字碑
    sz = ground(sx, sy)
    box(b, sx, sy, sz - 0.2, 0.95, 0.5, 0.42, GRANITE)
    box(b, sx, sy, sz + 0.22, 0.64, 0.16, 1.2, STONE)
    box(b, sx, sy, sz + 1.42, 0.76, 0.24, 0.1, GRANITE)
    random.setstate(st)

BS = 1.4   # 建筑整体放大系数（沙盘比例下让楼阁读得清）

def hall_jn(b, cx, cy, w, d, h, roof=DARK_TILE, wall=WHITE_WALL, double=False, z0=None, plat=0.14,
            roof_h=None, stair=False, ridge=0.6, plat_mat=GRANITE, col_mat=COLUMN):
    w, d, h = w * BS, d * BS, h * BS
    if z0 is None:
        z0 = base_z(cx, cy, w + 0.6, d + 0.6)
    keep(cx, cy, max(w, d) * 0.7 + 0.5)
    z = z0
    pw, pd = w + 0.5, d + 0.5
    box(b, cx, cy, z - 0.5, pw, pd, plat + 0.5, plat_mat)
    if stair:
        stairs(b, cx, cy - pd / 2, z, min(w * 0.4, 1.6), plat)
    z += plat
    over = 0.35 + 0.1 * h
    if roof_h is None:
        roof_h = 0.42 * d + 0.25
    def body(z, w, d, h):
        box(b, cx, cy, z, w - 0.16, d - 0.44, h, wall)
        n = max(3, int(round(w / 0.85)) + 1)
        r = 0.055 + 0.012 * h
        for i in range(n):
            x = cx - w / 2 + 0.14 + (w - 0.28) * i / (n - 1)
            prism(b, x, cy - d / 2 + 0.08, z, r, h, col_mat, n=6)
            prism(b, x, cy + d / 2 - 0.08, z, r, h, col_mat, n=6)
        box(b, cx, cy - d / 2 + 0.2, z + 0.08, w - 0.55, 0.05, h * 0.7, LATTICE)
        box(b, cx, cy + d / 2 - 0.2, z + 0.08, w - 0.55, 0.05, h * 0.7, LATTICE)
        box(b, cx, cy, z + h - 0.12, w + 0.12, d + 0.12, 0.15, WOOD)
    if double:
        h1 = h * 0.55
        body(z, w, d, h1)
        skirt_roof(b, cx, cy, z + h1 + 0.06, w + 2 * over, d + 2 * over, inset=over + 0.45, rise=0.42, mat=roof)
        z2 = z + h1 + 0.48
        w2, d2 = w - 0.9, d - 0.9
        h2 = h * 0.5
        body(z2 - 0.06, w2, d2, h2 + 0.06)
        hip_roof(b, cx, cy, z2 + h2 + 0.06, w2 + 2 * over, d2 + 2 * over, roof_h, roof, ridge=ridge)
    else:
        body(z, w, d, h)
        hip_roof(b, cx, cy, z + h + 0.06, w + 2 * over, d + 2 * over, roof_h, roof, ridge=ridge)
    return z0

def pavilion_jn(b, cx, cy, r, h, n=6, z0=None, double=False, roof=DARK_TILE, plat=0.18, phase=0.0):
    r, h = r * BS, h * BS
    if z0 is None:
        z0 = base_z(cx, cy, r * 2, r * 2)
    keep(cx, cy, r + 0.8)
    prism(b, cx, cy, z0 - 0.5, r + 0.4, plat + 0.5, GRANITE, n=n, phase=phase)
    z = z0 + plat
    for i in range(n):
        a = 2 * math.pi * i / n + phase
        prism(b, cx + r * 0.9 * math.cos(a), cy + r * 0.9 * math.sin(a), z, 0.06, h, COLUMN, n=6)
    prism(b, cx, cy, z, r * 0.92, 0.22, LATTICE, n=n, phase=phase)   # 美人靠
    prism(b, cx, cy, z + h - 0.12, r * 1.02, 0.14, WOOD, n=n, phase=phase)
    if double:
        cone(b, cx, cy, z + h, r + 0.6, r * 0.55, 0.32, roof, n=n, phase=phase)
        prism(b, cx, cy, z + h + 0.3, r * 0.5, h * 0.45, WHITE_WALL, n=n, phase=phase)
        poly_roof(b, cx, cy, z + h + 0.3 + h * 0.45, r * 0.78, h * 0.6, n, roof)
    else:
        poly_roof(b, cx, cy, z + h, r + 0.55, h * 0.8, n, roof)
    return z0

def pagoda(b, cx, cy, z0, stories, r0, sh, shrink=0.9, body=BRICK, roof=BRONZE_TILE, eave=0.7, slim=False):
    keep(cx, cy, r0 + 3)
    prism(b, cx, cy, z0 - 0.6, r0 + 1.4, 1.0, GRANITE, n=8)
    rail(b, [(cx + (r0 + 1.3) * math.cos(2 * math.pi * i / 8), cy + (r0 + 1.3) * math.sin(2 * math.pi * i / 8)) for i in range(8)],
         z0 + 0.4, step=0.6)
    z, r = z0 + 0.4, r0
    for i in range(stories):
        prism(b, cx, cy, z, r, sh, body, n=8)
        if not slim:
            prism(b, cx, cy, z + 0.04, r + 0.3, 0.07, WOOD, n=8)
            for k in range(8):
                a = 2 * math.pi * k / 8
                box(b, cx + (r + 0.28) * math.cos(a), cy + (r + 0.28) * math.sin(a), z + 0.11, 0.06, 0.06, 0.2, WOOD)
            for k in range(8):
                a = 2 * math.pi * (k + 0.5) / 8
                box(b, cx + (r - 0.02) * math.cos(a), cy + (r - 0.02) * math.sin(a), z + 0.25, 0.22, 0.22, sh * 0.5, LATTICE)
        cone(b, cx, cy, z + sh - 0.06, r + eave, r * 0.8, 0.34, roof, n=8)
        for k in range(8):
            a = 2 * math.pi * k / 8
            rod(b, (cx + (r + eave) * math.cos(a), cy + (r + eave) * math.sin(a), z + sh - 0.06),
                (cx + r * 0.8 * math.cos(a), cy + r * 0.8 * math.sin(a), z + sh + 0.28), 0.03, RIDGE, lift=0.01)
        z += sh + 0.26
        r *= shrink
    poly_roof(b, cx, cy, z - 0.02, r + eave * 0.95, r * 1.1 + 0.5, 8, roof, finial=False)
    zt = z - 0.02 + r * 1.1 + 0.5
    prism(b, cx, cy, zt - 0.1, 0.12, 1.2, FINIAL, n=6)
    for k in range(4):
        prism(b, cx, cy, zt + 0.15 + k * 0.25, 0.22 - 0.03 * k, 0.06, FINIAL, n=8)

HOUSES = []      # 网页导出时合并所有民居用的网格构建器
def _house(x, y, w, d, h, ang, rs):
    """一排联排的老房子：硬山瓦顶，两端和几户之间立马头墙（三级叠落，压黑瓦顶），正面一条木门板，背面和楼上开窗。
    原来每栋都是一样的白盒子加四坡顶。墙面有粉墙、青砖、红砖三种（rs 是按位置定种子的独立随机数）。"""
    b = B("House")
    z0 = ground(x, y) - 0.05
    r = rs.random()
    wall = WHITE_WALL if r < 0.62 else (GREYBRICK if r < 0.86 else RED_BRICK)
    two = h > 0.92
    zb = z0 + 0.08
    zr = zb + h
    rh = 0.36 * d + 0.15
    box(b, 0, 0, z0 - 0.3, w + 0.2, d + 0.2, 0.38, GRANITE)
    box(b, 0, 0, zb, w, d, h, wall)
    box(b, 0, -d / 2, zb + 0.06, w * 0.86, 0.03, min(0.34, h * 0.42), LATTICE)
    if two:
        box(b, 0, -d / 2, zr - 0.36, w * 0.86, 0.026, 0.2, LATTICE)
    box(b, 0, d / 2, (zr - 0.36) if two else (zb + 0.2), w * 0.8, 0.026, 0.2, LATTICE)
    hip_roof(b, 0, 0, zr, w + 0.06, d + 0.5, rh, DARK_TILE, ridge=1.0, curl=0.06)
    units = max(2, int(round(w / 0.95)))
    xs = [-w / 2, w / 2] + [-w / 2 + w * k / units for k in range(1, units) if rs.random() < 0.5]
    wm = WHITE_WALL if wall is WHITE_WALL else GREYBRICK
    dd = d + 0.36
    for xw in xs:
        # 三段叠着放，不套在一起：套着的话侧面重合，会渲染成黑块
        box(b, xw, 0, zb, 0.1, dd, h + 0.14, wm)
        box(b, xw, 0, zr + 0.14, 0.1, dd * 0.64, rh * 0.52, wm)
        box(b, xw, 0, zr + 0.14 + rh * 0.52, 0.1, dd * 0.3, rh * 0.5 + 0.02, wm)
        box(b, xw, 0, zr + 0.14, 0.17, dd + 0.08, 0.045, RIDGE)
        box(b, xw, 0, zr + 0.14 + rh * 0.52, 0.17, dd * 0.64 + 0.08, 0.045, RIDGE)
        box(b, xw, 0, zr + 0.16 + rh * 1.02, 0.17, dd * 0.3 + 0.08, 0.045, RIDGE)
    if not WEB:
        b.build(loc=(x, y, 0), rot=ang)
        return
    # 网页版：所有民居并进一个网格（每栋一个物体的话，一百多栋就是几百个小图元，文件大、绘制调用也多）
    if not HOUSES:
        HOUSES.append(B("Houses"))
    dst = HOUSES[0]
    c, s = math.cos(ang), math.sin(ang)
    off = len(dst.v)
    dst.v.extend((x + vx * c - vy * s, y + vx * s + vy * c, vz) for (vx, vy, vz) in b.v)
    dst.f.extend(tuple(i + off for i in f) for f in b.f)
    dst.m.extend(dst.mi(b.mats[mi]) for mi in b.m)
    dst.uv.extend(b.uv)

def house(x, y, w, d, h, ang):
    if isl_rho(x, y)[0] > 0.93:   # 岛缘之外不建房
        return
    if not MUTE[0]:
        # 横过来的那几栋截短：原来和竖排的一样长，会插进左右邻居
        _house(x, y, min(w, 2.3) if ang != 0.0 else w, d, h, ang, random.Random(int(round(x * 517 + y * 293)) + 3))
    keep(x, y, max(w, d) * 0.7)

def compound(b, cx, cy, w, d, wall_mat, nh=3, roof=DARK_TILE, z0=None, gate=True):
    if z0 is None:
        z0 = base_z(cx, cy, w, d)
    keep(cx, cy, max(w, d) * 0.72)
    for (x0, y0, x1, y1) in ((cx - w / 2, cy - d / 2, cx + w / 2, cy - d / 2), (cx - w / 2, cy + d / 2, cx + w / 2, cy + d / 2),
                             (cx - w / 2, cy - d / 2, cx - w / 2, cy + d / 2), (cx + w / 2, cy - d / 2, cx + w / 2, cy + d / 2)):
        # 东西向的两道墙通长，南北向的两道夹在中间：四角不再有两道墙重叠、面共面（渲染出来是黑块）
        horiz = x0 != x1
        ww = abs(x1 - x0) + 0.3 if horiz else 0.3
        dd = 0.3 if horiz else abs(y1 - y0) - 0.3
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, z0 - 0.3, ww, dd, 0.3 + 0.7, wall_mat)
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, z0 + 0.7, ww + 0.14, dd + (0.14 if horiz else -0.14), 0.1, DARK_TILE)
    if gate:
        hall_jn(b, cx, cy - d / 2, min(2.4, w * 0.4), 1.2, 0.9, roof=roof, wall=wall_mat, z0=z0, plat=0.1)
    for i in range(nh):
        t = (i + 0.5) / nh
        hw = min(w - 1.6, 2.6 + 1.0 * i)
        hall_jn(b, cx, cy - d / 2 + d * t + 0.3, hw, 1.6 + 0.3 * i, 1.0 + 0.25 * i, roof=roof, wall=wall_mat,
                z0=z0, double=(i == nh - 1), stair=True)
    for sx in (-1, 1):
        hall_jn(b, cx + sx * (w / 2 - 1.1), cy, 1.4, min(d * 0.45, 5.0), 0.8, roof=roof, wall=wall_mat, z0=z0, plat=0.08, ridge=0.8)
    return z0

def stone_lantern(b, x, y):
    """三潭印月的石塔。"""
    prism(b, x, y, -0.6, 0.38, 0.9, GRANITE, n=8)
    v, f = icosphere(x, y, 0.75, 0.42, sub=1, squash=1.0, jit=0.0)
    b.add(v, f, GRANITE)
    cone(b, x, y, 1.1, 0.5, 0.1, 0.4, GRANITE, n=8, uv=False)
    prism(b, x, y, 1.45, 0.06, 0.3, GRANITE, n=6)

def boat(x, y, ang, L, W, canopy=True):
    b = B("Boat")
    M = 10
    rows = []
    for i in range(M + 1):
        t = i / M
        xx = (t - 0.5) * L
        hw = max(0.06, W * 0.5 * math.sin(math.pi * t) ** 0.6)
        zt = 0.17 + 0.09 * (2 * t - 1) ** 2
        rows.append([(xx, -hw, zt), (xx, hw, zt), (xx, hw * 0.8, -0.14), (xx, -hw * 0.8, -0.14)])
    verts = [p for r in rows for p in r]
    for i in range(M):
        o, q = i * 4, (i + 1) * 4
        b.add(verts, [(o + 0, o + 1, q + 1, q + 0)], BOAT_DECK)
        b.add(verts, [(o + 1, o + 2, q + 2, q + 1)], BOAT_RED if canopy else BOAT_WOOD)
        b.add(verts, [(o + 2, o + 3, q + 3, q + 2)], BOAT_WOOD)
        b.add(verts, [(o + 3, o + 0, q + 0, q + 3)], BOAT_RED if canopy else BOAT_WOOD)
    if canopy:
        box(b, 0, 0, 0.2, L * 0.5, W * 0.72, 0.42, LATTICE)
        for sx in (-1, 1):
            for sy in (-1, 1):
                prism(b, sx * L * 0.3, sy * W * 0.38, 0.2, 0.03, 0.5, COLUMN, n=5)
        hip_roof(b, 0, 0, 0.7, L * 0.68, W * 1.05, 0.26, DARK_TILE, ridge=0.6, curl=0.1)
    else:
        box(b, 0, 0, 0.17, L * 0.28, W * 0.6, 0.18, BOAT_WOOD)
    b.build(loc=(x, y, 0), rot=ang)
# ----------------------------------------------------------------------------- 黄鹤楼 / 长江大桥 / 电视塔 / 江船
GOLD = tile_material("GlazedGold", (1.0, 0.62, 0.08), (1.0, 0.82, 0.24), rough=0.25, coat=0.6)
STEEL = principled("Steel", (0.42, 0.46, 0.50), rough=0.45, metal=0.5)
EAVE = principled("EaveTeal", (0.07, 0.24, 0.30), rough=0.55)
TRIM = principled("GoldTrim", (0.85, 0.62, 0.18), rough=0.35, metal=0.6)
CONCRETE = principled("Concrete", (0.62, 0.62, 0.60), rough=0.85)
ASPHALT = principled("Asphalt", (0.30, 0.30, 0.29), rough=0.95)
WHITE_HULL = principled("WhiteHull", (0.92, 0.92, 0.90), rough=0.4, coat=0.2)
RED_BRICK = noise_mix(principled("RedBrick", (0.52, 0.20, 0.14), rough=0.85), (0.46, 0.17, 0.12), (0.60, 0.26, 0.18), 14.0, bump=0.2)
GLASS = principled("Glass", (0.30, 0.40, 0.50), rough=0.15, metal=0.6, spec=0.8)
FACADE = noise_mix(principled("Facade", (0.78, 0.76, 0.72), rough=0.7), (0.70, 0.68, 0.64), (0.86, 0.84, 0.80), 6.0)
FACADE2 = principled("Facade2", (0.86, 0.80, 0.68), rough=0.7)
# 长江大桥
BR_PAINT = principled("BridgePaint", (0.21, 0.25, 0.25), rough=0.5, bevel=0)          # 钢桁梁的铁灰漆（浅了会和江水混成一片）
BR_STONE = noise_mix(principled("BridgeStone", (0.74, 0.72, 0.66), rough=0.85), (0.68, 0.66, 0.60), (0.79, 0.77, 0.71), 5.0)
BR_RAIL = principled("BridgeRail", (0.70, 0.72, 0.69), rough=0.7, bevel=0)             # 栏杆
PIER_WET = principled("PierWet", (0.30, 0.29, 0.24), rough=0.5, bevel=0)               # 桥墩水线处的水渍
ROAD_WHITE = principled("RoadWhite", (0.86, 0.86, 0.82), rough=0.8, bevel=0)
ROAD_YELLOW = principled("RoadYellow", (0.86, 0.66, 0.10), rough=0.8, bevel=0)
RAIL_BED = principled("RailBed", (0.24, 0.23, 0.21), rough=0.9, bevel=0)
PORTAL = principled("Portal", (0.03, 0.03, 0.035), rough=0.9, bevel=0)
TRAIN_GREEN = principled("TrainGreen", (0.09, 0.24, 0.15), rough=0.45, bevel=0)
CAR_BLUE = principled("CarBlue", (0.12, 0.24, 0.50), rough=0.35, bevel=0)
CAR_GREY = principled("CarGrey", (0.42, 0.43, 0.45), rough=0.35, bevel=0)
CAR_BLACK = principled("CarBlack", (0.06, 0.06, 0.07), rough=0.3, bevel=0)
BUS_GREEN = principled("BusGreen", (0.16, 0.46, 0.30), rough=0.4, bevel=0)
for _m in (GOLD, STEEL, EAVE, TRIM, CONCRETE, WHITE_HULL, ASPHALT, RED_BRICK, GLASS, FACADE, FACADE2,
           BR_PAINT, BR_STONE, BR_RAIL, PIER_WET, ROAD_WHITE, ROAD_YELLOW, RAIL_BED, PORTAL, TRAIN_GREEN, CAR_BLUE, CAR_GREY, CAR_BLACK, BUS_GREEN):
    add_fog(_m)
# 现代城区
FACADE3 = noise_mix(principled("Facade3", (0.62, 0.49, 0.38), rough=0.75), (0.56, 0.44, 0.34), (0.68, 0.55, 0.43), 6.0)   # 暖褐色面砖
FACADE4 = principled("Facade4", (0.54, 0.58, 0.62), rough=0.6)                             # 灰蓝色铝板
GLASS2 = principled("GlassBlue", (0.12, 0.29, 0.35), rough=0.15, metal=0.6, spec=0.8)     # 蓝绿色玻璃幕墙
FLATROOF = principled("FlatRoof", (0.42, 0.42, 0.41), rough=0.95, bevel=0)
for _m in (FACADE3, FACADE4, GLASS2, FLATROOF):
    add_fog(_m)
# 补充的真实景物
MARBLE = principled("WhiteMarble", (0.84, 0.83, 0.79), rough=0.5)
BRONZE = principled("Bronze", (0.25, 0.155, 0.07), rough=0.42, metal=0.7)        # 深一些：铜雕背后是米色的石墙，颜色浅了分不开
FERRY_BLUE = principled("FerryBlue", (0.10, 0.28, 0.52), rough=0.45)
for _m in (MARBLE, BRONZE, FERRY_BLUE):
    add_fog(_m)
# 路网和地块
TRACK_RED = principled("TrackRed", (0.50, 0.20, 0.15), rough=0.85, bevel=0)       # 塑胶跑道
COURT_GREEN = principled("CourtGreen", (0.15, 0.30, 0.23), rough=0.85, bevel=0)
COURT_BLUE = principled("CourtBlue", (0.17, 0.27, 0.38), rough=0.85, bevel=0)
SOIL = noise_mix(principled("Soil", (0.34, 0.26, 0.18), rough=0.95, bevel=0), (0.29, 0.22, 0.15), (0.40, 0.31, 0.21), 9.0)
for _m in (TRACK_RED, COURT_GREEN, COURT_BLUE, SOIL):
    add_fog(_m)
# 船尾迹、桥墩后的水纹：贴着水面的泡沫带。UV 的 u = 离源头多远（0 最浓，1 消失），v = 横向位置（两边淡）
FOAM = principled("Foam", (0.86, 0.84, 0.76), rough=0.7, bevel=0)
nt = FOAM.node_tree
def _fm(op, a, b):
    n = nt.nodes.new("ShaderNodeMath"); n.operation = op
    for k, v in enumerate((a, b)):
        if isinstance(v, (int, float)):
            n.inputs[k].default_value = v
        else:
            nt.links.new(v, n.inputs[k])
    return n.outputs[0]
_uv = nt.nodes.new("ShaderNodeUVMap")
_us = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(_uv.outputs["UV"], _us.inputs["Vector"])
_fade = _fm('POWER', _fm('MAXIMUM', _fm('SUBTRACT', 1.0, _us.outputs["X"]), 0.0), 1.3)
_bell = _fm('MULTIPLY', _fm('MULTIPLY', _us.outputs["Y"], _fm('SUBTRACT', 1.0, _us.outputs["Y"])), 4.0)
_fn = noise(nt, 2.4, 5.0)
_fa = _fm('MULTIPLY', _fm('MULTIPLY', _fade, _bell), map_range(nt, _fn.outputs["Fac"], 0.0, 1.0, 0.36, 0.66))
nt.links.new(_fm('MULTIPLY', _fa, float(arg("--foam", 0.8))), nt.nodes["Principled BSDF"].inputs["Alpha"])

RIDGE_GOLD = principled("RidgeGold", (0.33, 0.19, 0.045), rough=0.45, coat=0.3)     # 戗脊、檐口：比瓦面深一档的琉璃
EAVE_UNDER = principled("EaveUnder", (0.34, 0.10, 0.07), rough=0.6)                # 檐底的椽望：朱红
GABLE_RED = principled("GableRed", (0.20, 0.036, 0.026), rough=0.6)                # 抱厦的山花：深一档的朱红，晒到太阳才不发粉

def curved_roof(b, cx, cy, z, ho, hi, rise, mat, curl=0.9, flare=0.5, sag=0.15, seg=12, rows=5, t=0.12, ridge_t=0.085, tip=0.55):
    """方形的曲面屋顶（黄鹤楼的腰檐和攒尖顶）。檐口每边 seg 段：越靠近屋角，檐口抬得越高（起翘 curl）、
    伸得越远（出翘 flare），按三次方收在角上，中段是平的；屋面自檐口到上沿分 rows 排，中间下凹（sag），是一张曲面。
    四条戗脊跟着曲面走，脊头在屋角外再挑出一截。ho 檐口半宽，hi 上沿半宽，rise 檐口到上沿的高差。
    原来的 skirt_roof / poly_roof 每边只有三个点，翘角是一条斜直线，屋面是平板。"""
    n = 4 * seg
    def side_pt(k, i, r):
        sgn = -1.0 + 2.0 * i / seg
        a = abs(sgn) ** 3
        v = r / rows
        ex, ey, ez = sgn * (ho + flare * a), -(ho + flare * a), z + curl * a
        ix, iy, iz = sgn * hi, -hi, z + rise
        x, y = ex + (ix - ex) * v, ey + (iy - ey) * v
        zz = ez + (iz - ez) * v - sag * rise * math.sin(math.pi * v)
        for _ in range(k):
            x, y = -y, x
        return (cx + x, cy + y, zz), sgn * (ho + flare * a) * (1 - v) + sgn * hi * v, 1.7 * (z + rise * v)
    top, uvmap = [], {}
    for r in range(rows + 1):
        for k in range(4):
            for i in range(seg):
                p, u, vv = side_pt(k, i, r)
                top.append(p)
    def vid(r, j):
        return r * n + (j % n)
    faces, uvs = [], []
    for r in range(rows):
        for k in range(4):
            for i in range(seg):
                j = k * seg + i
                faces.append((vid(r, j), vid(r, j + 1), vid(r + 1, j + 1), vid(r + 1, j)))
                q = [side_pt(k, i, r), side_pt(k, i + 1, r), side_pt(k, i + 1, r + 1), side_pt(k, i, r + 1)]
                uvs.append([(u, vv) for (_, u, vv) in q])
    b.add(top, faces, mat, uvs=uvs)
    nt_ = len(top)
    bot = [(x, y, zz - t) for (x, y, zz) in top]
    b.add(bot, [tuple(reversed(f)) for f in faces], EAVE_UNDER)                # 檐底
    ring = [top[j] for j in range(n)] + [bot[j] for j in range(n)]
    b.add(ring, [(j, n + j, n + (j + 1) % n, (j + 1) % n) for j in range(n)], RIDGE_GOLD)   # 檐口
    for k in range(4):                                                         # 戗脊
        j = k * seg
        pts = [top[vid(r, j)] for r in range(rows + 1)]
        for a_, b_ in zip(pts[:-1], pts[1:]):
            rod(b, a_, b_, ridge_t, RIDGE_GOLD, lift=0.02)
        c0, c1 = mathutils.Vector(pts[0]), mathutils.Vector(pts[1])
        out = (c0 - c1); out.z = 0.0; out.normalize()
        tip_p = c0 + out * tip + mathutils.Vector((0, 0, tip * 0.75))
        rod(b, tuple(c0), tuple(tip_p), ridge_t * 0.75, RIDGE_GOLD, lift=0.02)  # 翘角尖
        prism(b, tip_p.x, tip_p.y, tip_p.z - 0.02, ridge_t * 0.9, ridge_t * 2.4, FINIAL, n=6)

def porch_roof(b, ox, oy, z, ang, hw, zmain, yclamp, mat, rk=1.0, t=0.1):
    """抱厦的歇山小顶，山面朝外。本地坐标：x 沿墙，y 朝外，原点在这一面墙的正中，z 从主檐的檐口高度算起。
    下面是三面的小檐（左、前、右），前面两个角起翘、出翘；上面是两坡的小屋顶，脊垂直于墙，
    朝外的三角形山花是朱红的，边上一道博风，尖上挂悬鱼。小檐和两坡都往里伸到和主檐屋面相交为止：
    zmain(y) 是主檐屋面在 y 处的高度，yclamp 是最多伸到哪里（上一层平座的边）。
    原来的 gable() 是脊平行于墙的一块斜板，贴在主檐上。"""
    c, s = math.cos(ang), math.sin(ang)
    def T(x, y, zz):
        return (ox + x * c - y * s, oy + x * s + y * c, z + zz)
    def yback(zz):
        lo, hi = -8.0, 1.5
        for _ in range(26):
            mid = (lo + hi) / 2
            if zmain(mid) > zz:
                lo = mid
            else:
                hi = mid
        return max(yclamp, lo - 0.1)
    fine = rk > 0.9
    ns, sf, rows, rg = (3, 6, 2, 3) if fine else (2, 4, 1, 2)
    ze = 0.15
    inset = 0.26 * hw
    hwi = hw - inset
    r1, r2 = 0.42 * inset, 0.5 * hwi
    yf = 1.5 + 0.65 * rk
    yfi = yf - inset
    curl, flare, sag = 0.5 * rk, 0.28 * rk, 0.15
    ybo, ybi = yback(ze), yback(ze + r1)
    N = 2 * ns + sf
    def skirt_pt(j, r):
        v = r / rows
        if j <= ns or j >= ns + sf:
            sx = -1.0 if j <= ns else 1.0
            u = (j if j <= ns else N - j) / ns
            a = u ** 3
            eo = (sx * (hw + flare * a), ybo + (yf - ybo) * u + flare * a)
            ei = (sx * hwi, ybi + (yfi - ybi) * u)
            side = True
        else:
            sg = -1.0 + 2.0 * (j - ns) / sf
            a = abs(sg) ** 3
            eo = (sg * (hw + flare * a), yf + flare * a)
            ei = (sg * hwi, yfi)
            side = False
        x, y = eo[0] + (ei[0] - eo[0]) * v, eo[1] + (ei[1] - eo[1]) * v
        zz = ze + curl * a * (1 - v) + r1 * v - sag * r1 * math.sin(math.pi * v)
        return T(x, y, zz), ((y if side else x), 1.7 * (z + ze + r1 * v))     # 瓦垄的 UV 不跟起翘走，不然翘角上的瓦纹被拉歪
    def sid(r, j):
        return r * (N + 1) + j
    top = [skirt_pt(j, r)[0] for r in range(rows + 1) for j in range(N + 1)]
    faces, uvs = [], []
    for r in range(rows):
        for j in range(N):
            faces.append((sid(r, j + 1), sid(r, j), sid(r + 1, j), sid(r + 1, j + 1)))
            uvs.append([skirt_pt(j + 1, r)[1], skirt_pt(j, r)[1], skirt_pt(j, r + 1)[1], skirt_pt(j + 1, r + 1)[1]])
    b.add(top, faces, mat, uvs=uvs)
    bot = [(x, y, zz - t) for (x, y, zz) in top]
    b.add(bot, [tuple(reversed(f)) for f in faces], EAVE_UNDER)                 # 檐底
    n1 = N + 1
    ring = top[:n1] + bot[:n1]
    b.add(ring, [(j, j + 1, n1 + j + 1, n1 + j) for j in range(N)], RIDGE_GOLD)   # 檐口
    rt = (0.075 if fine else 0.055) * rk
    for j in (ns, ns + sf):                                                     # 两条戗脊和翘角尖
        pts = [top[sid(r, j)] for r in range(rows + 1)]
        for a_, b_ in zip(pts[:-1], pts[1:]):
            rod(b, a_, b_, rt, RIDGE_GOLD, lift=0.02)
        c0, c1 = mathutils.Vector(pts[0]), mathutils.Vector(pts[1])
        out = (c0 - c1); out.z = 0.0; out.normalize()
        tip_p = c0 + out * (0.4 * rk) + mathutils.Vector((0, 0, 0.3 * rk))
        rod(b, tuple(c0), tuple(tip_p), rt * 0.75, RIDGE_GOLD, lift=0.02)
        prism(b, tip_p.x, tip_p.y, tip_p.z - 0.02, rt * 0.65, rt * 2.0, FINIAL, n=5)
    # 上面的两坡：自小檐的上沿（x = ±hwi）到脊（x = 0）
    yfe = yfi - 0.02
    prof = []
    for r in range(rg + 1):
        v = r / rg
        prof.append((hwi * (1 - v), ze + r1 + r2 * v - 0.1 * r2 * math.sin(math.pi * v)))
    ztop = prof[-1][1]
    for sx in (-1.0, 1.0):
        F = [T(sx * px, yfe, pz) for (px, pz) in prof]
        Bk = [T(sx * px, min(yfe - 0.3, yback(pz)), pz) for (px, pz) in prof]
        fu = [(yfe, 1.7 * (z + pz)) for (px, pz) in prof]
        bu = [(min(yfe - 0.3, yback(pz)), 1.7 * (z + pz)) for (px, pz) in prof]
        D = [(x, y, zz - 0.13) for (x, y, zz) in F]
        vs = F + Bk + D
        n2 = rg + 1
        fs, us, ff = [], [], []
        for r in range(rg):
            q = (r, n2 + r, n2 + r + 1, r + 1)
            qu = [fu[r], bu[r], bu[r + 1], fu[r + 1]]
            w_ = (r, r + 1, 2 * n2 + r + 1, 2 * n2 + r)
            if sx > 0:
                q, qu, w_ = tuple(reversed(q)), list(reversed(qu)), tuple(reversed(w_))
            fs.append(q); us.append(qu); ff.append(w_)
        b.add(vs, fs, mat, uvs=us)
        b.add(vs, ff, RIDGE_GOLD)                                               # 博风
        for a_, b_ in zip(F[:-1], F[1:]):
            rod(b, a_, b_, rt * 0.8, RIDGE_GOLD, lift=0.01)                     # 垂脊
    yg = yfe - 0.08                                                             # 山花
    G = [(-px, pz - 0.02) for (px, pz) in prof] + [(px, pz - 0.02) for (px, pz) in reversed(prof[:-1])]
    gv = [T(0.0, yg, ze + r1 - 0.04)] + [T(gx, yg, gz) for (gx, gz) in G]
    b.add(gv, [(0, k + 1, k + 2) for k in range(len(G) - 1)], GABLE_RED)
    hx, hy, _ = T(0.0, yg + 0.035, 0.0)
    rbox(b, hx, hy, z + ztop - 0.5 * r2, 0.2 * hwi, 0.05, 0.36 * r2, FINIAL, ang)   # 悬鱼
    rod(b, T(0.0, min(yfe - 0.3, yback(ztop)), ztop), T(0.0, yfe, ztop), rt, RIDGE_GOLD, lift=0.02)   # 正脊
    rod(b, T(0.0, yfe, ztop), T(0.0, yfe + 0.22 * rk, ztop + 0.2 * rk), rt * 0.8, RIDGE_GOLD, lift=0.02)
    return hwi

def crane_tower(b, cx, cy, z0, stories=5, w=13.0, story_h=1.9, roof=GOLD, platform=True):
    """黄鹤楼：层层平座朱栏、每面三翘角（主檐四角 + 中间抱厦两角）、顶层攒尖宝顶。"""
    keep(cx, cy, w + (7 if platform else 2))
    z = z0
    rk = min(1.0, w / 13.0 + 0.2)                                             # 小楼的翘角、脊按比例收
    if platform:
        for (pw, ph) in ((w + 14, 1.0), (w + 9, 0.9), (w + 4.5, 0.8)):
            box(b, cx, cy, z - 0.4, pw, pw, ph + 0.4, GRANITE)
            rail(b, [(cx - pw / 2, cy - pw / 2), (cx + pw / 2, cy - pw / 2), (cx + pw / 2, cy + pw / 2), (cx - pw / 2, cy + pw / 2)],
                 z + ph, step=0.6, mat=WHITE_WALL, post=0.3)
            for sy in (-1, 1):
                stairs(b, cx, cy + sy * (pw / 2), z, 3.2, ph, steps=4, dir=sy)
            box(b, cx, cy, z + ph, pw - 1.1, pw - 1.1, 0.035, STONE)            # 台面铺石板（原来是一整块光面的花岗石）
            z += ph
    for i in range(stories):
        last = i == stories - 1
        box(b, cx, cy, z, w + 1.6, w + 1.6, 0.22, WOOD)                      # 平座
        hwp = w / 2 + 0.7
        rail(b, [(cx - hwp, cy - hwp), (cx + hwp, cy - hwp), (cx + hwp, cy + hwp), (cx - hwp, cy + hwp)],
             z + 0.22, step=0.45, mat=COLUMN, post=0.32)                        # 朱红栏杆
        zb = z + 0.22
        box(b, cx, cy, zb, w - 0.5, w - 0.5, story_h, LATTICE)                  # 格扇墙
        n = max(4, int(round(w / 1.1)) + 1)
        for k in range(n):
            t = -w / 2 + 0.25 + (w - 0.5) * k / (n - 1)
            for (px, py) in ((cx + t, cy - w / 2 + 0.2), (cx + t, cy + w / 2 - 0.2), (cx - w / 2 + 0.2, cy + t), (cx + w / 2 - 0.2, cy + t)):
                prism(b, px, py, zb, 0.09, story_h, COLUMN, n=6)              # 朱红柱
        box(b, cx, cy, zb + story_h - 0.16, w + 0.5, w + 0.5, 0.2, EAVE)       # 檐枋（青绿彩画）
        box(b, cx, cy, zb + story_h - 0.28, w + 0.3, w + 0.3, 0.1, TRIM)
        rz = zb + story_h
        sides = ((0, 1, 0.0), (0, -1, math.pi), (1, 0, -math.pi / 2), (-1, 0, math.pi / 2))
        def porches(zm, yclamp):
            """四面的抱厦：歇山小顶，底下凸出半间的格扇、四根柱、一道檐枋。"""
            for (dx, dy, ang) in sides:
                ox, oy = cx + dx * w / 2, cy + dy * w / 2
                hwi = porch_roof(b, ox, oy, rz, ang, 0.21 * w, zm, yclamp, roof, rk=rk)
                bw, fy = hwi * 1.84, 0.5 * rk
                ca, sa = math.cos(ang), math.sin(ang)
                def L(x, y):
                    return ox + x * ca - y * sa, oy + x * sa + y * ca
                mx, my = L(0.0, (fy - 0.6) / 2)
                rbox(b, mx, my, zb, bw, fy + 0.6, story_h - 0.03, LATTICE, ang)
                mx, my = L(0.0, (fy + 0.12 - 0.3) / 2)
                rbox(b, mx, my, rz - 0.17, bw + 0.24, fy + 0.42, 0.2, EAVE, ang)
                for fx in ((-0.5, 0.5) if rk <= 0.9 else (-0.5, -1 / 6, 1 / 6, 0.5)):
                    px, py = L(fx * (bw - 0.04), fy + 0.02)
                    prism(b, px, py, zb, 0.09 * min(1.0, rk + 0.1), story_h - 0.17, COLUMN, n=6)
        if not last:
            curved_roof(b, cx, cy, rz, (w + 3.0) / 2, (w + 3.0) / 2 - 2.0, 0.8, roof, curl=0.95 * rk, flare=0.55 * rk, sag=0.16,
                        ridge_t=0.11 * rk, tip=0.55 * rk)
            zm = lambda y: 0.8 * (lambda v: v - 0.16 * math.sin(math.pi * v))(min(1.0, max(0.0, (1.5 - y) / 2.0)))
            porches(zm, 0.33)
            z = rz + 0.75
            w -= 1.0
        else:
            r = (w + 3.0) / 2 * math.sqrt(2)
            hh = w * 0.42 + 1.2
            curved_roof(b, cx, cy, rz, (w + 3.0) / 2, 0.15, hh, roof, curl=1.05 * rk, flare=0.6 * rk, sag=0.2, rows=8,
                        ridge_t=0.12 * rk, tip=0.6 * rk)
            run = (w + 3.0) / 2 - 0.15
            zm = lambda y: hh * (lambda v: v - 0.2 * math.sin(math.pi * v))(min(1.0, max(0.0, (1.5 - y) / run)))
            porches(zm, -99.0)
            zt = rz + hh
            prism(b, cx, cy, zt - 0.1, 0.24, 0.5, FINIAL, n=8)
            for k in range(3):
                prism(b, cx, cy, zt + 0.4 + k * 0.45, 0.44 - 0.1 * k, 0.12, FINIAL, n=8)
            prism(b, cx, cy, zt + 0.4, 0.08, 2.0, FINIAL, n=6)
    return z

def yangtze_bridge(b, p0, p1):
    """武汉长江大桥（1957 年）。照真桥的做法：
    正桥是 9 孔钢桁梁，公路在桁架顶上、铁路在桁架里面（原来把桁架立在公路上面，像一道栏杆），腹杆是带竖杆的菱形；
    8 个江中桥墩，下段带分水尖；两岸各一对桥头堡，顶上是重檐攒尖的亭子；引桥是连拱高架，缓缓落到地面。
    p0 东岸端，p1 西岸端。返回江中桥墩的位置。"""
    (x0, y0), (x1, y1) = p0, p1
    L = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / L, (y1 - y0) / L
    nx, ny = -dy, dx
    ang = math.atan2(dy, dx)
    def P(s, off=0.0, z=0.0):
        return (x0 + dx * s + nx * off, y0 + dy * s + ny * off, z)
    def G(s, off=0.0):
        x, y, _ = P(s, off)
        return ground(x, y)
    def bx(s, off, z0, ls, lo, h, mat):
        """沿桥轴摆放的长方体：ls 顺桥向的长，lo 横桥向的宽。"""
        x, y, _ = P(s, off)
        rbox(b, x, y, z0, ls, lo, h, mat, ang)
    def sbox(s0, s1, o0, o1, za0, za1, zb0, zb1, mat):
        """两端高度不同的条块（引桥是斜的）：s0 端底 za0、顶 za1；s1 端底 zb0、顶 zb1。"""
        if s0 > s1:
            s0, s1, za0, za1, zb0, zb1 = s1, s0, zb0, zb1, za0, za1
        v = [P(s0, o0, za0), P(s0, o1, za0), P(s0, o1, za1), P(s0, o0, za1),
             P(s1, o0, zb0), P(s1, o1, zb0), P(s1, o1, zb1), P(s1, o0, zb1)]
        b.add(v, [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (3, 7, 6, 2), (1, 2, 6, 5), (0, 4, 7, 3)], mat)

    # 不种树的范围沿用旧桥的，一处不改：这些范围一变，后面所有随机摆放的树和房子都会跟着变
    for k in range(1, 8):
        x, y, _ = P(L * k / 8); keep(x, y, 3.5)
    for (s, sgn) in ((0.0, -1), (L, 1)):
        for q in range(0, 27, 3):
            xq, yq, _ = P(s + sgn * q); keep(xq, yq, 3.0)
    for q in range(0, int(L), 4):
        xq, yq, _ = P(q); keep(xq, yq, 2.8)

    g = bridge_layout()
    cE, cW = g["cE"], g["cW"]            # 两岸桥头堡的位置
    # 桁高和主桁间距比真桥的比例大：照真比例做，从沙盘的俯视角度看桁架几乎全被挑出的桥面挡住，只剩一条线
    W, WV, TW = 3.0, 2.5, 2.0            # 公路桥面宽、引桥拱墙宽、两片主桁的间距
    ZB, HT = 2.1, 2.2                    # 下弦离水面的高度（船要从下面过）、桁高
    ZT = ZB + HT
    ZR = ZT + 0.25                       # 公路路面
    sLE, sLW = -BRIDGE_LAND - 6.0, L + BRIDGE_LAND          # 东岸是平地，引桥多走一段，坡才不陡；西岸落在龟山坡上
    zLE, zLW = G(sLE) + 0.08, G(sLW) + 0.08
    def ease(t):
        a = 0.25                         # 前四分之一是竖曲线，后面匀坡
        t = max(0.0, min(1.0, t))
        return (t * t / (2 * a) if t < a else t - a / 2) / (1 - a / 2)
    def zf(s):
        """公路路面高度：正桥水平，引桥缓缓落到地面。"""
        if s < cE - 1.2:
            return ZR - (ZR - zLE) * ease((cE - 1.2 - s) / (cE - 1.2 - sLE))
        if s > cW + 1.2:
            return ZR - (ZR - zLW) * ease((s - cW - 1.2) / (sLW - cW - 1.2))
        return ZR

    # ---- 正桥钢桁梁：9 孔，每孔 4 个节间；上下弦、竖杆、交叉斜杆（菱形）、托人行道的悬臂托架
    LT = cW - cE
    n = 9 * 4
    hp = LT / n
    for side in (-1, 1):
        off = side * TW / 2
        rod(b, P(cE, off, ZB), P(cW, off, ZB), 0.10, BR_PAINT)
        rod(b, P(cE, off, ZT - 0.16), P(cW, off, ZT - 0.16), 0.10, BR_PAINT)
        for j in range(n + 1):
            s = cE + j * hp
            rod(b, P(s, off, ZB), P(s, off, ZT), 0.06, BR_PAINT)
            if j < n:
                rod(b, P(s, off, ZB + 0.06), P(s + hp, off, ZT - 0.06), 0.066, BR_PAINT)     # 两根斜杆粗细不同：一样粗的话交叉处的面重合，会渲染成黑块
                rod(b, P(s, off, ZT - 0.06), P(s + hp, off, ZB + 0.06), 0.058, BR_PAINT)
                rod(b, P(s + hp / 2, off, ZB), P(s + hp / 2, off, ZT), 0.04, BR_PAINT)
            rod(b, P(s, off, ZT - 0.55), P(s, side * (W / 2 - 0.1), ZT + 0.04), 0.03, BR_PAINT)
    for j in range(n + 1):
        s = cE + j * hp
        rod(b, P(s, -TW / 2, ZB), P(s, TW / 2, ZB), 0.05, BR_PAINT)
        rod(b, P(s, -TW / 2, ZT - 0.14), P(s, TW / 2, ZT - 0.14), 0.04, BR_PAINT)
    # 下层铁路：桥面板、两股道的钢轨、一列绿皮车
    bx((cE + cW) / 2, 0.0, ZB + 0.08, LT, TW - 0.2, 0.07, RAIL_BED)
    for o in (-0.51, -0.39, 0.39, 0.51):
        rod(b, P(cE, o, ZB + 0.15), P(cW, o, ZB + 0.15), 0.012, STEEL)
    zc = ZB + 0.18
    for k in range(11):
        sc = cE + 8.0 + k * 2.12
        if sc + 1.1 > cW - 2.0:
            break
        body = BOAT_RED if k == 0 else TRAIN_GREEN                 # 车头
        bx(sc, 0.45, zc, 2.0, 0.25, 0.27, body)
        bx(sc, 0.45, zc + 0.27, 1.94, 0.20, 0.04, RAIL_BED)
        bx(sc, 0.45, zc + 0.09, 2.004, 0.254, 0.03, ROAD_YELLOW)
        if k:
            bx(sc, 0.45, zc + 0.15, 1.8, 0.256, 0.06, GLASS)

    # ---- 公路桥面：板、沥青、人行道、边梁连栏杆、标线
    def deck(s0, s1):
        z0, z1 = zf(s0), zf(s1)
        sbox(s0, s1, -W / 2, W / 2, z0 - 0.18, z0 - 0.03, z1 - 0.18, z1 - 0.03, CONCRETE)
        sbox(s0, s1, -W / 2 + 0.43, W / 2 - 0.43, z0 - 0.03, z0, z1 - 0.03, z1, ASPHALT)
        sbox(s0, s1, -0.02, 0.02, z0 - 0.02, z0 + 0.004, z1 - 0.02, z1 + 0.004, ROAD_YELLOW)
        sa, sb = s0 + (s1 - s0) * 0.25, s0 + (s1 - s0) * 0.75
        for o in (-0.52, 0.52):
            sbox(sa, sb, o - 0.015, o + 0.015, zf(sa) - 0.02, zf(sa) + 0.004, zf(sb) - 0.02, zf(sb) + 0.004, ROAD_WHITE)
        for sd in (-1, 1):
            a, c = sorted((sd * (W / 2 - 0.43), sd * W / 2))
            sbox(s0, s1, a, c, z0 - 0.03, z0 + 0.035, z1 - 0.03, z1 + 0.035, STONE)
            a, c = sorted((sd * (W / 2 - 0.06), sd * (W / 2 + 0.012)))
            sbox(s0, s1, a, c, z0 - 0.20, z0 + 0.045, z1 - 0.20, z1 + 0.045, CONCRETE)       # 边梁
            a, c = sorted((sd * (W / 2 - 0.045), sd * (W / 2 - 0.005)))
            sbox(s0, s1, a, c, z0 + 0.02, z0 + 0.16, z1 + 0.02, z1 + 0.16, BR_RAIL)          # 栏杆
    def lamp(s):
        z = zf(s)
        for sd in (-1, 1):
            x, y, _ = P(s, sd * (W / 2 - 0.2))
            prism(b, x, y, z + 0.03, 0.022, 0.62, BR_PAINT, n=5)
            rbox(b, x, y, z + 0.62, 0.09, 0.09, 0.07, WHITE_HULL, ang)
    cuts = [cE - 1.2 + (cW - cE + 2.4) * k / 18 for k in range(19)]
    ne = max(2, int(round((cE - 1.2 - sLE) / 2.0)))
    nw = max(2, int(round((sLW - cW - 1.2) / 2.0)))
    cuts = [sLE + (cE - 1.2 - sLE) * k / ne for k in range(ne)] + cuts + [cW + 1.2 + (sLW - cW - 1.2) * (k + 1) / nw for k in range(nw)]
    for k in range(len(cuts) - 1):
        deck(cuts[k], cuts[k + 1])
        if k:
            lamp(cuts[k])
    # 桥上的车：四条车道，间距随机（自己的随机数状态，不影响别处）
    st = random.getstate(); random.seed(1957)
    for sd in (-1, 1):
        for ln in (0.27, 0.77):
            s = sLE + random.uniform(1.0, 5.0)
            while s < sLW - 2.0:
                bus = random.random() < 0.13
                ln_len = 0.95 if bus else random.uniform(0.34, 0.42)
                wd = 0.21 if bus else 0.16
                o = sd * ln
                z0, z1 = zf(s) + 0.012, zf(s + ln_len) + 0.012
                if bus:
                    sbox(s, s + ln_len, o - wd / 2, o + wd / 2, z0, z0 + 0.27, z1, z1 + 0.27, random.choice((BUS_GREEN, WHITE_HULL, BUS_GREEN)))
                    sbox(s + 0.03, s + ln_len - 0.03, o - wd / 2 - 0.004, o + wd / 2 + 0.004, z0 + 0.13, z0 + 0.21, z1 + 0.13, z1 + 0.21, GLASS)
                else:
                    body = random.choice((WHITE_HULL, WHITE_HULL, CAR_GREY, CAR_GREY, CAR_BLACK, CAR_BLUE, BOAT_RED, ROAD_YELLOW))
                    sbox(s, s + ln_len, o - wd / 2, o + wd / 2, z0, z0 + 0.075, z1, z1 + 0.075, body)
                    sbox(s + 0.09, s + ln_len - 0.07, o - wd / 2 + 0.012, o + wd / 2 - 0.012, z0 + 0.075, z0 + 0.13, z1 + 0.075, z1 + 0.13, PORTAL)
                s += ln_len + random.uniform(1.2, 6.0)
    random.setstate(st)

    # ---- 江中桥墩：下段带分水尖、略有收分，上段墩身，墩帽，支座；水线处一圈水渍
    piers = []
    hc, ha, nose = TW / 2 + 0.45, 0.34, 0.5
    def pier_ring(s, k, z):
        pts = [(-ha, -hc), (0.0, -hc - nose), (ha, -hc), (ha, hc), (0.0, hc + nose), (-ha, hc)]
        return [P(s + a * k, o * k, z) for (a, o) in pts]
    def pier_part(s, k0, k1, z0, z1, mat):
        v = pier_ring(s, k0, z0) + pier_ring(s, k1, z1)
        f = [(i, (i + 1) % 6, 6 + (i + 1) % 6, 6 + i) for i in range(6)] + [tuple(range(6, 12)), tuple(reversed(range(6)))]
        b.add(v, f, mat)
    for k in range(1, 9):
        s = cE + LT * k / 9
        pier_part(s, 1.12, 1.0, -2.6, 1.2, CONCRETE)
        pier_part(s, 1.065, 1.055, -0.06, 0.24, PIER_WET)
        bx(s, 0.0, 1.2, 0.56, TW + 0.5, 0.6, CONCRETE)
        bx(s, 0.0, 1.8, 0.8, TW + 0.8, 0.2, CONCRETE)
        for sd in (-1, 1):
            bx(s, sd * TW / 2, 2.0, 0.3, 0.26, 0.13, RAIL_BED)
        piers.append(P(s)[:2])

    # ---- 桥头堡：一对方塔夹着桥面，塔顶是重檐四角攒尖的亭子；两塔之间是桥台，临江一面是铁路的门洞
    def bridgehead(c, sgn):
        gz = min(G(c + a, o) for a in (-1.3, 0.0, 1.3) for o in (-1.5, 0.0, 1.5)) - 0.5
        bx(c + sgn * 0.175, 0.0, gz, 2.05, W - 0.02, ZR - 0.05 - gz, BR_STONE)
        bx(c - sgn * 0.86, 0.0, ZB + 0.1, 0.03, 1.2, 0.9, PORTAL)
        bx(c - sgn * 0.87, 0.0, ZB + 1.0, 0.05, 1.4, 0.1, GRANITE)
        for sd in (-1, 1):
            o = sd * (W / 2 + 0.85)
            x, y, _ = P(c, o)
            gs = [G(c + a, o + e) for a in (-1, 1) for e in (-1, 1)]
            tz, gm = min(gs) - 0.5, max(gs)
            bx(c, o, tz, 2.0, 2.0, gm + 0.35 - tz, GRANITE)
            bx(c, o, tz, 1.7, 1.7, ZR + 0.62 - tz, BR_STONE)
            bx(c, o, ZR - 0.3, 1.78, 1.78, 0.08, GRANITE)
            bx(c, o, ZR + 0.62, 1.94, 1.94, 0.09, GRANITE)
            z = gm + 0.9
            while z < ZR + 0.3:                                  # 竖条窗
                for lat in (-0.45, 0.0, 0.45):
                    for e in (-1, 1):
                        bx(c + e * 0.85, o + lat, z, 0.02, 0.12, 0.27, PORTAL)
                    bx(c + lat, o + sd * 0.85, z, 0.12, 0.02, 0.27, PORTAL)
                z += 0.5
            zp = ZR + 0.71
            for e in (-1, 1):
                bx(c + e * 0.9, o, zp, 0.06, 1.86, 0.14, BR_STONE)
                bx(c, o + e * 0.9, zp, 1.74, 0.06, 0.14, BR_STONE)
            bx(c, o, zp, 0.95, 0.95, 0.62, BR_STONE)
            for e in (-1, 1):
                bx(c + e * 0.48, o, zp + 0.06, 0.02, 0.36, 0.44, PORTAL)
                bx(c, o + e * 0.48, zp + 0.06, 0.36, 0.02, 0.44, PORTAL)
            for ea in (-1, 1):
                for eo in (-1, 1):
                    xc, yc, _ = P(c + ea * 0.68, o + eo * 0.68)
                    prism(b, xc, yc, zp, 0.055, 0.62, BR_STONE, n=6)
            poly_roof(b, x, y, zp + 0.60, 1.5, 0.5, 4, mat=DARK_TILE, curl=0.12, finial=False, phase=ang + math.pi / 4)
            bx(c, o, zp + 0.78, 0.62, 0.62, 0.42, BR_STONE)
            poly_roof(b, x, y, zp + 1.18, 0.95, 0.5, 4, mat=DARK_TILE, curl=0.10, finial=True, phase=ang + math.pi / 4)

    # ---- 引桥：连拱高架；离地不够起拱的一段改成实心挡墙
    def approach(c, sgn, sL):
        S = lambda q: c + sgn * q
        Q = abs(sL - c)
        top = lambda q: zf(S(q)) - 0.05                           # 拱墙顶埋在桥面板里
        hw, q0, bay, N = WV / 2, 1.2, 3.2, 12
        k = 0
        while True:
            qa, qb = q0 + k * bay, q0 + (k + 1) * bay
            if qb > Q - 1.0:
                break
            oa, ob = qa + (0.2 if k else 0.0), qb - 0.2
            gmx = max(G(S(q), o) for q in (oa, (oa + ob) / 2, ob) for o in (-hw, 0.0, hw))
            crown = min(zf(S(oa)), zf(S(ob))) - 0.42
            R = (ob - oa) / 2
            spring = max(crown - R, gmx + 0.22)
            if crown - spring < 0.3:
                break
            rows = []
            for i in range(N + 1):
                u = -1.0 + 2.0 * i / N
                q = (oa + ob) / 2 + u * R
                rows.append((S(q), spring + (crown - spring) * math.sqrt(max(0.0, 1.0 - u * u)), top(q)))
            rows.sort()
            v = []
            for (s, za, zt) in rows:
                v += [P(s, -hw, za), P(s, hw, za), P(s, hw, zt), P(s, -hw, zt)]
            f = [(0, 3, 2, 1)]
            for i in range(N):
                o_, q_ = i * 4, (i + 1) * 4
                f += [(o_, o_ + 1, q_ + 1, q_), (o_ + 3, q_ + 3, q_ + 2, o_ + 2), (o_ + 1, o_ + 2, q_ + 2, q_ + 1), (o_, q_, q_ + 3, o_ + 3)]
            f.append((N * 4, N * 4 + 1, N * 4 + 2, N * 4 + 3))
            b.add(v, f, BR_STONE)
            gmn = min(G(S(q), o) for q in (qb - 0.2, qb + 0.2) for o in (-hw, hw)) - 0.5
            sbox(S(qb - 0.2), S(qb + 0.2), -hw - 0.04, hw + 0.04, gmn, top(qb - 0.2), gmn, top(qb + 0.2), BR_STONE)
            k += 1
        qs = q0 + k * bay
        m = max(1, int(round((Q - qs) / 2.0)))
        for i in range(m):
            qa, qb = qs + (Q - qs) * i / m, qs + (Q - qs) * (i + 1) / m
            gmn = min(G(S(q), o) for q in (qa, qb) for o in (-hw, hw)) - 0.5
            sbox(S(qa), S(qb), -hw, hw, gmn, top(qa), gmn, top(qb), BR_STONE)
        return k

    # ---- 落地以后的大道：沥青路面跟着地面走，两侧人行道
    def avenue(sa, sb):
        m = max(1, int(round(abs(sb - sa) / 2.0)))
        for i in range(m):
            s0, s1 = sa + (sb - sa) * i / m, sa + (sb - sa) * (i + 1) / m
            z0, z1 = G(s0) + 0.07, G(s1) + 0.07
            sbox(s0, s1, -1.07, 1.07, z0 - 0.6, z0, z1 - 0.6, z1, ASPHALT)
            sbox(s0, s1, -0.02, 0.02, z0 - 0.02, z0 + 0.004, z1 - 0.02, z1 + 0.004, ROAD_YELLOW)
            for sd in (-1, 1):
                a, c = sorted((sd * 1.07, sd * 1.5))
                sbox(s0, s1, a, c, z0 - 0.6, z0 + 0.035, z1 - 0.6, z1 + 0.035, STONE)

    bridgehead(cE, -1)
    bridgehead(cW, 1)
    ke = approach(cE, -1, sLE)
    kw = approach(cW, 1, sLW)
    sE_end = (x0 - 44.7) / -dx                                   # 东岸：接到高楼街区的路口
    avenue(sLE, sE_end)
    sW_end = sLW
    while isl_rho(*P(sW_end + 1.0)[:2])[0] < 0.955 and sW_end < sLW + 16.0:
        sW_end += 1.0
    avenue(sLW, sW_end)
    # 大道两侧的行道树
    st = random.getstate(); random.seed(1958)
    for (sa, sb) in ((sLE - 1.5, sE_end + 1.0), (sLW + 1.5, sW_end - 1.0)):
        m = int(abs(sb - sa) / 3.0)
        for i in range(m + 1):
            s = sa + (sb - sa) * i / max(1, m)
            for sd in (-1, 1):
                x, y, _ = P(s, sd * 2.45)
                if ground(x, y) < 2.2:
                    plant("ginkgo" if (i + sd) % 3 else "tree", x, y, random.uniform(1.1, 1.45))
    random.setstate(st)
    print(f"[yc] bridge: cE={cE:.2f} cW={cW:.2f} truss={LT:.1f} zLE={zLE:.2f} zLW={zLW:.2f} arches E/W={ke}/{kw} avenue E to s={sE_end:.1f}, W to s={sW_end:.1f}")
    return piers

def wakes(boats, piers, flow):
    """船尾迹和桥墩后的水纹：贴着水面的半透明泡沫带（材质 Foam 按 UV 淡出）。只用于成图，网页版不导出。
    boats: [(x, y, 航向, 船长, 船宽)]；piers: [(x, y)]；flow: 水流方向（单位向量）。"""
    b = B("Wakes")
    def strip(pts, z=0.02):
        """pts: [(x, y, 半宽, u)]。"""
        for i in range(len(pts) - 1):
            (xa, ya, wa, ua), (xb, yb, wb, ub) = pts[i], pts[i + 1]
            ll = math.hypot(xb - xa, yb - ya)
            if ll < 1e-6:
                continue
            ex, ey = (xb - xa) / ll, (yb - ya) / ll
            px, py = -ey, ex
            v = [(xa - px * wa, ya - py * wa, z), (xb - px * wb, yb - py * wb, z), (xb + px * wb, yb + py * wb, z), (xa + px * wa, ya + py * wa, z)]
            if any(isl_rho(q[0], q[1])[0] > 0.985 for q in v):
                continue                                         # 尾迹不伸出沙盘
            b.add(v, [(0, 1, 2, 3)], FOAM, uvs=[[(ua, 0.0), (ub, 0.0), (ub, 1.0), (ua, 1.0)]])
    M = 10
    for (x, y, ang, L, W) in boats:
        hx, hy = math.cos(ang), math.sin(ang)
        strip([(x - hx * (L * 0.40 + t * 3.0 * L), y - hy * (L * 0.40 + t * 3.0 * L), W * (0.34 + 0.80 * t), 0.12 + 0.88 * t)
               for t in (i / M for i in range(M + 1))])
        for sd in (-1, 1):                                       # 船头两侧的八字波
            a = ang + math.pi + sd * math.radians(19.0)
            ax, ay = math.cos(a), math.sin(a)
            bxs, bys = x + hx * L * 0.36, y + hy * L * 0.36
            strip([(bxs + ax * t * 3.0 * L, bys + ay * t * 3.0 * L, 0.13 + 0.50 * t, 0.05 + 0.95 * t) for t in (i / M for i in range(M + 1))], z=0.024)
    fx, fy = flow
    for (x, y) in piers:
        strip([(x + fx * (1.3 + t * 6.5), y + fy * (1.3 + t * 6.5), 0.42 + 0.55 * t, 0.5 + 0.5 * t) for t in (i / 6 for i in range(7))], z=0.016)
    b.build()

def tv_tower(b, cx, cy, z0):
    """龟山电视塔。"""
    keep(cx, cy, 3.5)
    prism(b, cx, cy, z0 - 0.5, 1.7, 1.2, CONCRETE, n=10)
    cone(b, cx, cy, z0 + 0.7, 1.2, 0.55, 3.5, CONCRETE, n=12, uv=False)
    prism(b, cx, cy, z0 + 4.2, 0.5, 8.0, CONCRETE, n=12)
    cone(b, cx, cy, z0 + 11.6, 0.5, 1.8, 0.9, CONCRETE, n=12, uv=False)
    prism(b, cx, cy, z0 + 12.5, 2.0, 1.2, WHITE_WALL, n=12)
    prism(b, cx, cy, z0 + 13.7, 1.3, 0.4, CONCRETE, n=12)
    prism(b, cx, cy, z0 + 14.1, 0.14, 5.0, STEEL, n=6)

def _face_cols(b, cx, cy, w, d, mat, step, width, out, zb, zt, edge):
    """沿四个立面排一列列竖条（窗间墙、竖向窗带、幕墙竖梃）：width 宽、凸出 out。
    edge=True 时两端各贴一根（略微收进墙角，免得和侧面共面）；否则居中等分。"""
    for (ln, along_x) in ((w, True), (d, False)):
        n = max(2, int(round(ln / step)) + (1 if edge else 0))
        for k in range(n):
            if edge:
                u = -ln / 2 + 0.02 + width / 2 + (ln - 0.04 - width) * k / (n - 1)
            else:
                u = -ln / 2 + ln * (k + 0.5) / n
            for s in (-1, 1):
                if along_x:
                    box(b, cx + u, cy + s * d / 2, zb, width, 2 * out, zt - zb, mat)
                else:
                    box(b, cx + s * w / 2, cy + u, zb, 2 * out, width, zt - zb, mat)

def _roof(b, cx, cy, zt, w, d, rim, rs, n_box):
    """平屋顶：屋面、四周女儿墙（四段对接）、几个高矮不一的设备间。"""
    box(b, cx, cy, zt, w + 0.04, d + 0.04, 0.05, FLATROOF)
    t_, h_ = 0.08, 0.17
    for s in (-1, 1):
        box(b, cx, cy + s * (d / 2 + 0.04 - t_ / 2), zt, w + 0.08, t_, h_, rim)
        box(b, cx + s * (w / 2 + 0.04 - t_ / 2), cy, zt, t_, d + 0.08 - 2 * t_, h_, rim)
    for j in range(n_box):
        mw, md = rs.uniform(0.45, min(1.2, w * 0.35)), rs.uniform(0.4, min(0.9, d * 0.35))
        mx = cx + rs.uniform(-1, 1) * (w / 2 - mw / 2 - 0.25)
        my = cy + rs.uniform(-1, 1) * (d / 2 - md / 2 - 0.25)
        box(b, mx, my, zt + 0.05, mw, md, 0.24 + 0.13 * j, CONCRETE if j % 2 == 0 else FACADE4)

TOWER_N = {}     # 各种楼型建了几栋（日志里看分布）
def _clad(b, cx, cy, w, d, zb, zt, fh, wall, glass, sides=(1, 1, 1, 1), pier=0.64, pw=0.22, piers=True):
    """给一个方盒体量开窗：每层一条玻璃带，只在 sides 标出的面上露出来（南 -y、东 +x、北 +y、西 -x），
    其余的面缩在墙里，是实墙（板楼的山墙）；露出的面上再排窗间墙。一层一个盒子，不因为分面多出几何。"""
    s0, s1, s2, s3 = sides
    e, r = 0.016, 0.03
    x0, x1 = cx - w / 2 - (e if s3 else -r), cx + w / 2 + (e if s1 else -r)
    y0, y1 = cy - d / 2 - (e if s0 else -r), cy + d / 2 + (e if s2 else -r)
    nf = max(1, int(round((zt - zb) / fh)))
    f = (zt - zb) / nf
    for k in range(nf):
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, zb + k * f + 0.27 * f, x1 - x0, y1 - y0, 0.44 * f, glass)
    if not piers:
        return
    def col(ln, fixed, along_x):
        n = max(2, int(round(ln / pier)) + 1)
        for k in range(n):
            u = -ln / 2 + 0.02 + pw / 2 + (ln - 0.04 - pw) * k / (n - 1)
            if along_x:
                box(b, cx + u, fixed, zb, pw, 0.07, zt - zb, wall)
            else:
                box(b, fixed, cy + u, zb, 0.07, pw, zt - zb, wall)
    if s0: col(w, cy - d / 2, True)
    if s2: col(w, cy + d / 2, True)
    if s1: col(d, cx + w / 2, False)
    if s3: col(d, cx - w / 2, False)

def _curtain(b, cx, cy, w, d, zb, zt, fh, gm, frame, band, fin):
    """玻璃幕墙的一段体量：玻璃盒子，每层一道楼板线（band 是线的高度：细的是铝框，粗的是实墙的窗下墙），竖梃间距 fin（0 = 不要）。"""
    box(b, cx, cy, zb, w, d, zt - zb, gm)
    nf = max(1, int(round((zt - zb) / fh)))
    f = (zt - zb) / nf
    for k in range(1, nf + 1):
        box(b, cx, cy, zb + k * f - band, w + 0.03, d + 0.03, band, frame)
    if fin > 0:
        _face_cols(b, cx, cy, w, d, frame, fin, 0.07, 0.035, zb, zt, True)

def _roofkit(b, cx, cy, zt, w, d, rs, solar=False, tank=True):
    """屋顶上的零碎：水箱、成排的太阳能热水器（住宅楼）、空调外机。小到网页版看不出的不导出。"""
    if tank:
        prism(b, cx + rs.uniform(-0.3, 0.3) * w, cy + rs.uniform(0.1, 0.28) * d, zt + 0.05, 0.2, 0.3, CONCRETE, n=10)
    px, py = rs.uniform(-0.25, 0.25) * w, rs.uniform(-0.3, -0.05) * d
    if WEB:
        return
    if solar:
        nx = max(2, int((w - 0.7) / 0.42))
        for i in range(nx):
            for j in range(2):
                box(b, cx - (nx - 1) * 0.21 + i * 0.42, cy - d * 0.2 + j * 0.3, zt + 0.07, 0.28, 0.15, 0.03, PORTAL)
    else:
        for i in range(3):
            box(b, cx + px + (i - 1) * 0.34, cy + py, zt + 0.05, 0.22, 0.2, 0.13, FACADE4)

def tower_block(b, cx, cy, w, d, floors, glassy, wr, z0, rs, lot):
    """现代高楼。原来三种做法都是一个直上直下的方盒子，四个立面一模一样，屋顶一块灰板。
    现在每种做法都有体量上的变化（读得出轮廓和阴影），立面分正面、背面和山墙：
      - 写字楼：玻璃幕墙的楼身旁边立一个实墙的核心筒；或者分三段逐层收进；或者整块玻璃体加屋顶机房。
        楼板线有细铝框和粗窗下墙两种，竖梃有疏、密和不要三种；
      - 住宅板楼：进深收窄，朝南是一列列凸出来的阳台（白栏板一层一条），背面是凸出屋面的楼梯间，
        两头的山墙是实墙，只有一条竖窗；屋顶有水箱和成排的太阳能热水器；
      - 住宅塔楼：十字形平面（两个体量交叉，凹角里是深的阴影），中间一段高出屋面；
      - 竖向窗带的塔楼：顶上两层收进，其中一部分再戴一个四坡瓦顶（九十年代高楼常见的"小帽子"）。
    多数带裙楼，裙楼有雨篷和屋顶绿地。
    floors / glassy / wr 是 city() 按原来的顺序抽的随机数；其余变化都用 rs（按街区定种子的独立随机数，不动全局的）。
    所有体量都不出 w × d 的范围（裙楼不出地块 lot）。顶面高度相同又互相重叠的面会渲染成黑块，所以交叉的体量高度都错开。"""
    H = floors * 0.62
    nf = max(4, int(round(H / 0.41)))
    fh = H / nf
    zt = z0 + H
    box(b, cx, cy, z0 - 0.5, w + 0.4, d + 0.4, 0.5 + 0.03, CONCRETE)
    wall = FACADE2 if wr < 0.3 else FACADE
    if not glassy and rs.random() < 0.35:
        wall = FACADE3
    if rs.random() < (0.8 if glassy else 0.45) and floors >= 7:          # 裙楼
        ex, ey = rs.uniform(0.5, 1.0), rs.uniform(0.4, 0.8)
        px0, px1 = max(lot[0] + 0.1, cx - w / 2 - ex), min(lot[2] - 0.1, cx + w / 2 + ex)
        py0, py1 = max(lot[1] + 0.1, cy - d / 2 - ey), min(lot[3] - 0.1, cy + d / 2 + ey)
        pcx, pcy, pw, pd, ph = (px0 + px1) / 2, (py0 + py1) / 2, px1 - px0, py1 - py0, 0.84
        box(b, pcx, pcy, z0, pw, pd, ph, FACADE4 if glassy else CONCRETE)
        box(b, pcx, pcy, z0 + 0.08, pw + 0.04, pd + 0.04, 0.28, GLASS)
        box(b, pcx, pcy, z0 + 0.50, pw + 0.04, pd + 0.04, 0.20, GLASS)
        box(b, pcx, pcy, z0 + ph, pw + 0.07, pd + 0.07, 0.05, FLATROOF)
        # 裙楼屋顶露在楼身外面的一条：绿地；朝南的入口上一片雨篷
        side = rs.choice((-1, 1))
        gw = (px1 - (cx + w / 2)) if side > 0 else ((cx - w / 2) - px0)
        if gw > 0.35:
            gx = (cx + w / 2 + px1) / 2 if side > 0 else (px0 + cx - w / 2) / 2
            box(b, gx, pcy, z0 + ph + 0.05, gw - 0.22, pd - 0.3, 0.03, LAWN)
        if py0 - 0.3 > lot[1]:
            box(b, cx, py0 - 0.14, z0 + 0.40, min(1.3, w * 0.4), 0.3, 0.04, WHITE_WALL)
    if glassy:
        gm = GLASS2 if rs.random() < 0.55 else GLASS
        frame = FACADE4 if rs.random() < 0.6 else CONCRETE
        st, sp, fn = rs.random(), rs.random(), rs.random()
        # 粗的窗下墙（横向长窗）/ 细的铝框。粗的不能太粗、也不能用白墙：第一版 0.16 的白色窗下墙占了层高的四成，
        # 缩到成图的大小整栋楼成了白盒子，城区里那几栋蓝绿色的玻璃楼就没了
        band, bmat = (0.11, frame) if sp < 0.25 else (0.07, frame)
        fin = 0.0 if (sp < 0.25 and fn < 0.6) else (0.4 if fn > 0.75 else 0.78)
        if st < 0.4 and floors >= 7:
            # 楼身 + 核心筒：实墙的筒体贴在一头，比楼身高出一截
            TOWER_N["核心筒写字楼"] = TOWER_N.get("核心筒写字楼", 0) + 1
            sd = rs.choice((-1, 1))
            cw, cd, top = w * 0.27, d * 0.72, rs.uniform(0.55, 0.95)
            sw = w - cw + 0.06
            sx = cx - sd * (cw - 0.06) / 2
            _curtain(b, sx, cy, sw, d, z0, zt, fh, gm, bmat, band, fin)
            _roof(b, sx, cy, zt, sw, d, frame, rs, 1)
            _roofkit(b, sx, cy, zt, sw, d, rs, tank=False)
            kx, ky = cx + sd * (w - cw) / 2, cy + rs.choice((-1, 1)) * (d - cd) / 2 * 0.6
            core = FACADE3 if gm is GLASS2 else FACADE4                    # 筒体用深一档的面材（蓝绿玻璃配褐色面砖，灰蓝玻璃配铝板），和玻璃楼身分得开
            box(b, kx, ky, z0, cw, cd, H + top, core)
            for k in range(3, nf, 3):                                      # 筒体的墙面每三层一道分缝线，不然是一整块板
                box(b, kx, ky, z0 + k * fh - 0.02, cw + 0.03, cd + 0.03, 0.035, CONCRETE)
            box(b, kx + sd * (cw / 2 - 0.02), ky, z0 + 0.5, 0.07, 0.16, H + top - 0.9, GLASS)       # 筒体外侧的一条竖窗
            box(b, kx, ky, z0 + H + top, cw + 0.06, cd + 0.06, 0.06, FLATROOF)
            prism(b, kx, ky, z0 + H + top + 0.06, 0.035, rs.uniform(1.0, 2.0), STEEL, n=6)
        elif st < 0.75 and floors >= 9:
            # 三段收进：下段占满，中段、上段各往一个角收，两个面始终是平的，另外两个面出台阶
            TOWER_N["收进写字楼"] = TOWER_N.get("收进写字楼", 0) + 1
            ax, ay = rs.choice((-1, 1)), rs.choice((-1, 1))
            z1, z2 = z0 + int(round(nf * 0.55)) * fh, z0 + int(round(nf * 0.82)) * fh
            w2, d2 = w - 0.75, d - 0.6
            w3, d3 = w2 - 0.65, d2 - 0.5
            c2 = (cx + ax * 0.375, cy + ay * 0.3)
            c3 = (c2[0] + ax * 0.325, c2[1] + ay * 0.25)
            _curtain(b, cx, cy, w, d, z0, z1, fh, gm, bmat, band, fin)
            _roof(b, cx, cy, z1, w, d, frame, rs, 0)
            _curtain(b, c2[0], c2[1], w2, d2, z1, z2, fh, gm, bmat, band, fin)
            _roof(b, c2[0], c2[1], z2, w2, d2, frame, rs, 0)
            _curtain(b, c3[0], c3[1], w3, d3, z2, zt, fh, gm, bmat, band, fin)
            _roof(b, c3[0], c3[1], zt, w3, d3, frame, rs, 1)
            prism(b, c3[0], c3[1], zt + 0.05, 0.035, rs.uniform(1.2, 2.4), STEEL, n=6)
        else:
            TOWER_N["玻璃盒写字楼"] = TOWER_N.get("玻璃盒写字楼", 0) + 1
            _curtain(b, cx, cy, w, d, z0, zt, fh, gm, bmat, band, fin)
            _roof(b, cx, cy, zt, w, d, frame, rs, 1)
            _roofkit(b, cx, cy, zt, w, d, rs, tank=False)
            if floors >= 9:                                                # 顶上收进的机房层和天线
                box(b, cx, cy, zt + 0.05, w * 0.58, d * 0.58, 0.62, gm)
                box(b, cx, cy, zt + 0.67, w * 0.58 + 0.06, d * 0.58 + 0.06, 0.06, frame)
                prism(b, cx + w * 0.12, cy, zt + 0.73, 0.035, rs.uniform(0.9, 1.9), STEEL, n=6)
    elif rs.random() < 0.55:
        acc = rs.choice((FACADE3, RED_BRICK, FACADE4, WHITE_WALL))
        if rs.random() < 0.62:
            # 住宅板楼：进深收窄，南面一列列阳台，北面楼梯间，两头实墙
            TOWER_N["住宅板楼"] = TOWER_N.get("住宅板楼", 0) + 1
            db = min(d - 0.66, max(1.5, 0.6 * w))
            by = cy - d / 2 + 0.34 + db / 2
            box(b, cx, by, z0, w, db, H, wall)
            _clad(b, cx, by, w, db, z0, zt, fh, wall, GLASS, sides=(1, 0, 1, 0))
            for s in (-1, 1):                                              # 山墙上一条竖窗
                box(b, cx + s * (w / 2 - 0.02), by + rs.uniform(-0.2, 0.2) * db, z0 + 0.45, 0.07, 0.2, H - 0.8, GLASS)
            box(b, cx, by, zt - 0.07, w + 0.06, db + 0.06, 0.07, acc)      # 檐口一道色带
            nbay = 2 if w < 3.7 else 3
            bw_ = w / nbay * 0.5
            for j in range(nbay):                                          # 阳台：玻璃在里，两侧隔墙，白栏板一层一条
                x = cx - w / 2 + (j + 0.5) * w / nbay
                yf = by - db / 2
                box(b, x, yf - 0.125, z0, bw_, 0.35, H - 0.1, GLASS)
                for s in (-1, 1):
                    box(b, x + s * bw_ / 2, yf - 0.145, z0, 0.06, 0.39, H - 0.04, acc)
                for k in range(nf):
                    box(b, x, yf - 0.135, z0 + k * fh - 0.02, bw_ + 0.04, 0.37, fh * 0.42, WHITE_WALL)
            ncore = 1 if w < 3.6 else 2
            for j in range(ncore):                                         # 楼梯间：凸出北墙，高出屋面
                x = cx - w / 2 + (j + 0.5) * w / ncore
                yb = by + db / 2
                box(b, x, yb + 0.1, z0, 0.62, 0.3, H + 0.42, wall)
                box(b, x, yb + 0.235, z0 + 0.4, 0.14, 0.05, H - 0.3, GLASS)
                box(b, x, yb + 0.1, z0 + H + 0.42, 0.68, 0.36, 0.04, FLATROOF)
            _roof(b, cx, by, zt, w, db, wall, rs, 0)
            _roofkit(b, cx, by, zt, w, db, rs, solar=True)
        else:
            # 住宅塔楼：十字形平面，中间一段高出去
            TOWER_N["十字住宅"] = TOWER_N.get("十字住宅", 0) + 1
            da, wb, up = d * 0.56, w * 0.48, fh * rs.choice((1, 2))
            box(b, cx, cy, z0, w, da, H, wall)
            _clad(b, cx, cy, w, da, z0, zt, fh, wall, GLASS)
            box(b, cx, cy, z0, wb, d, H + up, acc if acc is not WHITE_WALL else wall)
            _clad(b, cx, cy, wb, d, z0, zt + up, fh, acc if acc is not WHITE_WALL else wall, GLASS, pier=0.5, pw=0.16)
            _roof(b, cx, cy, zt, w, da, wall, rs, 0)
            _roof(b, cx, cy, zt + up, wb, d, wall, rs, 1)
            _roofkit(b, cx, cy, zt + up, wb, d, rs, solar=True)
    else:
        # 塔楼：竖向窗带，楼板线横着压过去；顶上两层收进，有的再戴一个四坡瓦顶
        TOWER_N["窗带塔楼"] = TOWER_N.get("窗带塔楼", 0) + 1
        box(b, cx, cy, z0, w, d, H, wall)
        _face_cols(b, cx, cy, w, d, GLASS, 0.72, 0.36, 0.022, z0 + 0.4, zt - 0.2, False)
        for k in range(1, nf):
            box(b, cx, cy, z0 + k * fh - 0.05, w + 0.07, d + 0.07, 0.05, wall)
        box(b, cx, cy, z0, w + 0.09, d + 0.09, 2 * fh - 0.05, CONCRETE if wall is not FACADE3 else FACADE)    # 两层高的基座
        box(b, cx, cy, z0 + 0.12, w + 0.11, d + 0.11, fh * 0.9, GLASS)
        _roof(b, cx, cy, zt, w, d, wall, rs, 1)
        cw, cd, chh = w - 0.9, d - 0.9, 2 * fh
        box(b, cx, cy, zt + 0.05, cw, cd, chh, wall)
        box(b, cx, cy, zt + 0.05 + 0.12, cw + 0.03, cd + 0.03, fh * 0.44, GLASS)
        box(b, cx, cy, zt + 0.05 + fh + 0.12, cw + 0.03, cd + 0.03, fh * 0.44, GLASS)
        if rs.random() < 0.5:
            hip_roof(b, cx, cy, zt + 0.05 + chh, cw + 0.34, cd + 0.34, 0.5 + 0.12 * min(cw, cd),
                     BRONZE_TILE if rs.random() < 0.5 else DARK_TILE, ridge=0.3, curl=0.03, ridge_beam=False)
        else:
            box(b, cx, cy, zt + 0.05 + chh, cw + 0.08, cd + 0.08, 0.07, FLATROOF)
            prism(b, cx, cy, zt + 0.12 + chh, 0.03, rs.uniform(0.6, 1.3), STEEL, n=6)

def lowrise(b, cx, cy, w, d, nf, z0, rs, pitched=False):
    """沿街的多层楼：三到七层，窗带加窗间墙。原来四面一样、屋顶一块板；现在长的楼两头多半是实墙的山墙（一条竖窗），
    一半的楼在朝阳的长面上挂两三列阳台，平屋顶有女儿墙，屋顶上是太阳能热水器或空调外机。
    rs 的取数次数和原来一样（它是街区自己的随机数，后面还要用来摆绿地、行道树和车）；新加的变化用 r2。"""
    wall = rs.choice((FACADE, FACADE2, FACADE3, FACADE3, RED_BRICK, FACADE4))
    r2 = random.Random(int(round(cx * 977 + cy * 131)) * 7 + nf)
    fh = 0.36
    H = nf * fh
    zt = z0 + H
    box(b, cx, cy, z0 - 0.4, w + 0.16, d + 0.16, 0.42, CONCRETE)
    box(b, cx, cy, z0, w, d, H, wall)
    along_x = w >= d
    L, S = max(w, d), min(w, d)
    blank = r2.random() < 0.55 and L > 1.3 * S
    balc = r2.random() < 0.5 and nf >= 4
    _clad(b, cx, cy, w, d, z0, zt, fh, wall, GLASS, sides=(((1, 0, 1, 0) if along_x else (0, 1, 0, 1)) if blank else (1, 1, 1, 1)), pier=0.6, pw=0.2)
    if blank:
        for s in (-1, 1):
            if along_x:
                box(b, cx + s * (w / 2 - 0.02), cy, z0 + 0.3, 0.07, 0.18, H - 0.5, GLASS)
            else:
                box(b, cx, cy + s * (d / 2 - 0.02), z0 + 0.3, 0.18, 0.07, H - 0.5, GLASS)
    if balc:
        n = 2 if L < 3.4 else 3
        bw_ = L / n * 0.46
        for j in range(n):
            u = -L / 2 + (j + 0.5) * L / n
            for k in range(nf):
                if along_x:                                          # 朝南
                    box(b, cx + u, cy - d / 2 - 0.07, z0 + k * fh - 0.01, bw_, 0.2, fh * 0.42, WHITE_WALL)
                else:                                                # 朝东
                    box(b, cx + w / 2 + 0.07, cy + u, z0 + k * fh - 0.01, 0.2, bw_, fh * 0.42, WHITE_WALL)
    if pitched:
        hip_roof(b, cx, cy, zt, w + 0.3, d + 0.3, 0.3, BRONZE_TILE if rs.random() < 0.5 else DARK_TILE, ridge=0.78, curl=0.02, ridge_beam=False)
        return
    _roof(b, cx, cy, zt, w, d, wall, r2, 0)
    box(b, cx + rs.uniform(-0.25, 0.25) * w, cy + rs.uniform(-0.2, 0.2) * d, zt + 0.05, 0.5, 0.42, 0.26, CONCRETE)
    if not WEB:
        if balc:                                                     # 住宅：一排太阳能热水器
            m = max(2, int((L - 0.6) / 0.42))
            for i in range(m):
                u = -(m - 1) * 0.21 + i * 0.42
                if along_x:
                    box(b, cx + u, cy - d * 0.28, zt + 0.07, 0.28, 0.15, 0.03, PORTAL)
                else:
                    box(b, cx - w * 0.28, cy + u, zt + 0.07, 0.15, 0.28, 0.03, PORTAL)
        else:
            for i in range(2):
                box(b, cx + r2.uniform(-0.3, 0.3) * w, cy + r2.uniform(-0.3, 0.3) * d, zt + 0.05, 0.22, 0.2, 0.13, FACADE4)

def car(b, x, y, z, ang, rs):
    body = rs.choice((WHITE_HULL, WHITE_HULL, CAR_GREY, CAR_GREY, CAR_BLACK, CAR_BLUE, BOAT_RED, ROAD_YELLOW))
    ln = rs.uniform(0.34, 0.42)
    rbox(b, x, y, z, ln, 0.16, 0.075, body, ang)
    rbox(b, x, y, z + 0.075, ln * 0.52, 0.136, 0.055, PORTAL, ang)

def city(x0s, y0s, x1s, y1s, floors=(5, 14), glassy=0.35, bw=14.0, bd=12.0, street=2.6, density=0.9):
    """现代城区：沥青街道网格；每个街区一块铺装地块，上面 1~3 栋高楼、几栋沿街的多层楼、一两块绿地、一圈行道树，街上有车和黄线。
    高楼的位置、大小、层数照原来的顺序抽全局随机数（别处的树和房子才不会跟着变），其余的都用按街区定种子的随机数。"""
    b = B("City")
    x = x0s
    while x + bw < x1s:
        y = y0s
        while y + bd < y1s:
            cx, cy = x + bw / 2, y + bd / 2
            if (lake_depth(cx, cy) < -6 and ground(cx, cy) < 2.0 and not blocked(cx, cy)
                    and isl_rho(cx, cy)[0] < 0.93 and random.random() < density):
                gs = [ground(cx + sx * bw / 2, cy + sy * bd / 2) for sx in (-1, 1) for sy in (-1, 1)]
                gz, gb = max(gs), min(gs) - 0.45
                box(b, cx, cy, gz - 0.35, bw + street, bd + street, 0.4, ASPHALT)       # 街区（含道路）
                if gz - gb > 0.9:                                                       # 坡地上的街区：下面垫石砌护坡，原来是一块悬空的板
                    box(b, cx, cy, gb, bw + street - 0.1, bd + street - 0.1, gz - 0.35 - gb, STONE)
                box(b, cx, cy, gz + 0.05, bw - 0.8, bd - 0.8, 0.06, STONE)              # 地块铺装
                keep(cx, cy, max(bw, bd) * 0.75)
                BLOCKS.append({"kind": "city", "cx": cx, "cy": cy, "hx": (bw + street) / 2, "hy": (bd + street) / 2,
                               "px": bw + street, "py": bd + street, "bw": bw, "bd": bd, "street": street})
                seed = int(round(cx * 131 + cy * 977))
                rs = random.Random(seed + 7)
                lot = (cx - bw / 2 + 0.4, cy - bd / 2 + 0.4, cx + bw / 2 - 0.4, cy + bd / 2 - 0.4)
                occ, solid = [], []
                def hit(r):
                    return any(r[0] < o[2] and o[0] < r[2] and r[1] < o[3] and o[1] < r[3] for o in occ)
                def free(r):
                    return r[0] >= lot[0] and r[1] >= lot[1] and r[2] <= lot[2] and r[3] <= lot[3] and not hit(r)
                for i in range(random.randint(1, 3)):
                    w, d = random.uniform(2.8, 4.8), random.uniform(2.4, 3.8)
                    bx = cx + random.uniform(-bw / 2 + w / 2 + 0.6, bw / 2 - w / 2 - 0.6)
                    by = cy + random.uniform(-bd / 2 + d / 2 + 0.6, bd / 2 - d / 2 - 0.6)
                    fl, gl, wr = random.randint(*floors), random.random() < glassy, random.random()
                    keep(bx, by, max(w, d) * 0.8)
                    # 同一街区里的楼原来会互相穿插：重叠的挪到旁边的空处，挪不开就不建
                    for (ox, oy) in ((0, 0), (1.5, 0), (-1.5, 0), (0, 1.5), (0, -1.5), (3, 0), (-3, 0), (0, 3), (0, -3),
                                     (3, 3), (-3, 3), (3, -3), (-3, -3), (4.5, 0), (-4.5, 0), (4.5, 3), (-4.5, 3), (4.5, -3), (-4.5, -3)):
                        tx, ty = bx + ox, by + oy
                        r = (tx - w / 2 - 0.5, ty - d / 2 - 0.45, tx + w / 2 + 0.5, ty + d / 2 + 0.45)
                        if abs(tx - cx) <= bw / 2 - w / 2 - 0.6 and abs(ty - cy) <= bd / 2 - d / 2 - 0.6 and not hit(r):
                            tower_block(b, tx, ty, w, d, fl, gl, wr, gz + 0.11, rs, lot)
                            occ.append((r[0] - 0.55, r[1] - 0.4, r[2] + 0.55, r[3] + 0.4))            # 留出裙楼的位置
                            solid.append((tx - w / 2, ty - d / 2, tx + w / 2, ty + d / 2))
                            break
                for i in range(2):
                    kind = "ginkgo" if random.random() < 0.5 else "tree"
                    tx, ty, ts = cx + random.uniform(-bw / 2, bw / 2), cy + random.uniform(-bd / 2, bd / 2), random.uniform(1.0, 1.4)
                    MUTE[0] = any(o[0] < tx < o[2] and o[1] < ty < o[3] for o in occ)     # 落在楼里的不种（照常消耗随机数）
                    plant(kind, tx, ty, ts, z=gz + 0.1)
                    MUTE[0] = False
                # ---- 以下用这个街区自己的随机数状态
                st = random.getstate(); random.seed(seed + 11)
                n_low = 0
                for i in range(22):                                                    # 沿街的多层楼
                    w2, d2 = random.uniform(2.4, 4.6), random.uniform(1.5, 2.1)
                    side, u, nfl = random.randrange(4), random.uniform(-1.0, 1.0), random.randint(3, 7)
                    if side < 2:
                        px = cx + u * (bw / 2 - 0.4 - 0.5 - w2 / 2)
                        py = cy + (-1 if side == 0 else 1) * (bd / 2 - 0.4 - 0.55 - d2 / 2)
                    else:
                        w2, d2 = d2, w2
                        px = cx + (-1 if side == 2 else 1) * (bw / 2 - 0.4 - 0.55 - w2 / 2)
                        py = cy + u * (bd / 2 - 0.4 - 0.5 - d2 / 2)
                    r = (px - w2 / 2 - 0.3, py - d2 / 2 - 0.3, px + w2 / 2 + 0.3, py + d2 / 2 + 0.3)
                    if n_low < 4 and free(r):
                        lowrise(b, px, py, w2, d2, nfl, gz + 0.11, random)
                        occ.append(r); solid.append((px - w2 / 2, py - d2 / 2, px + w2 / 2, py + d2 / 2))
                        n_low += 1
                n_lawn = 0
                for i in range(10):                                                    # 楼间绿地
                    w3, d3 = random.uniform(1.8, 3.6), random.uniform(1.3, 2.4)
                    px, py = cx + random.uniform(-1, 1) * (bw / 2 - 1.2 - w3 / 2), cy + random.uniform(-1, 1) * (bd / 2 - 1.2 - d3 / 2)
                    k1, k2, s1, s2 = random.random(), random.random(), random.uniform(0.9, 1.25), random.uniform(0.9, 1.25)
                    r = (px - w3 / 2 - 0.15, py - d3 / 2 - 0.15, px + w3 / 2 + 0.15, py + d3 / 2 + 0.15)
                    if n_lawn < 2 and free(r):
                        box(b, px, py, gz + 0.11, w3, d3, 0.04, LAWN)
                        plant("tree" if k1 < 0.6 else "maple", px - w3 * 0.22, py, s1, z=gz + 0.13, force=True)
                        if w3 > 2.6:
                            plant("ginkgo" if k2 < 0.5 else "tree", px + w3 * 0.25, py + d3 * 0.1, s2, z=gz + 0.13, force=True)
                        occ.append(r); n_lawn += 1
                hx, hy = bw / 2 - 0.4, bd / 2 - 0.4                                   # 行道树：沿地块四边
                for (ln, fixed, along_x) in ((2 * hx, -hy + 0.3, True), (2 * hx, hy - 0.3, True), (2 * hy, -hx + 0.3, False), (2 * hy, hx - 0.3, False)):
                    m = int(ln / 2.3)
                    for k in range(m):
                        u = -ln / 2 + ln * (k + 0.5) / m + random.uniform(-0.25, 0.25)
                        px, py = (cx + u, cy + fixed) if along_x else (cx + fixed, cy + u)
                        kd, ss = random.random(), random.uniform(0.72, 0.98)
                        if not any(o[0] - 0.12 < px < o[2] + 0.12 and o[1] - 0.12 < py < o[3] + 0.12 for o in solid):
                            plant("ginkgo" if kd < 0.4 else "tree", px, py, ss, z=gz + 0.09, force=True)
                for i in range(random.randint(7, 12)):                                 # 街上的车
                    side, u, lane = random.randrange(4), random.uniform(-1.0, 1.0), random.uniform(0.3, 1.25)
                    if side < 2:
                        car(b, cx + u * (bw / 2 - 0.5), cy + (-1 if side == 0 else 1) * (hy + lane), gz + 0.062, 0.0, random)
                    else:
                        car(b, cx + (-1 if side == 2 else 1) * (hx + lane), cy + u * (bd / 2 - 0.5), gz + 0.062, math.pi / 2, random)
                for s in (-1, 1):                                                      # 街道中线（和邻街区的并成双黄线）
                    box(b, cx, cy + s * ((bd + street) / 2 - 0.035), gz + 0.04, bw + street - 0.6, 0.03, 0.014, ROAD_YELLOW)
                    box(b, cx + s * ((bw + street) / 2 - 0.035), cy, gz + 0.04, 0.03, bd + street - 0.6, 0.0145, ROAD_YELLOW)
                random.setstate(st)
            y += bd + street
        x += bw + street
    b.build()

def hull(b, L, W, zt, side_mat, deck_mat, flat=False):
    M = 10
    rows = []
    for i in range(M + 1):
        t = i / M
        xx = (t - 0.5) * L
        hw = max(0.06, W * 0.5 * (math.sin(math.pi * t) ** (0.35 if flat else 0.6)))
        z = zt + (0.04 if flat else 0.09) * (2 * t - 1) ** 2
        rows.append([(xx, -hw, z), (xx, hw, z), (xx, hw * 0.85, -0.2), (xx, -hw * 0.85, -0.2)])
    verts = [p for r in rows for p in r]
    for i in range(M):
        o, q = i * 4, (i + 1) * 4
        b.add(verts, [(o + 0, o + 1, q + 1, q + 0)], deck_mat)
        b.add(verts, [(o + 1, o + 2, q + 2, q + 1)], side_mat)
        b.add(verts, [(o + 2, o + 3, q + 3, q + 2)], side_mat)
        b.add(verts, [(o + 3, o + 0, q + 0, q + 3)], side_mat)

def barge(x, y, ang, L=6.5, W=1.8):
    b = B("Barge")
    hull(b, L, W, 0.22, RIDGE, BOAT_DECK, flat=True)
    box(b, 0.3, 0, 0.22, L * 0.55, W * 0.72, 0.38, BOAT_WOOD)               # 货舱
    box(b, -L * 0.38, 0, 0.22, 1.0, W * 0.7, 0.65, WHITE_WALL)             # 驾驶楼
    box(b, -L * 0.38, 0, 0.87, 0.6, W * 0.5, 0.12, RIDGE)
    b.build(loc=(x, y, 0), rot=ang)

def cruise(x, y, ang, L=8.5, W=2.3):
    b = B("Cruise")
    hull(b, L, W, 0.3, WHITE_HULL, BOAT_DECK)
    box(b, 0.2, 0, 0.3, L * 0.68, W * 0.86, 0.6, WHITE_HULL)
    box(b, 0.2, 0, 0.42, L * 0.68 + 0.04, W * 0.86 + 0.04, 0.18, LATTICE)   # 一层舷窗
    box(b, 0.5, 0, 0.9, L * 0.5, W * 0.72, 0.5, WHITE_HULL)
    box(b, 0.5, 0, 1.0, L * 0.5 + 0.04, W * 0.72 + 0.04, 0.16, LATTICE)
    box(b, 1.2, 0, 1.4, L * 0.22, W * 0.55, 0.35, WHITE_HULL)
    prism(b, -L * 0.15, 0, 1.4, 0.18, 0.7, BOAT_RED, n=8)
    b.build(loc=(x, y, 0), rot=ang)

def path(b, pts, w=0.9, mat=STONE, lift=0.03):
    PATHS.append(list(pts))
    P, L = polyline(pts)
    s = 0.0
    while s < L:
        x, y, dx, dy = P(s)
        rbox(b, x, y, surface(x, y) + lift - 0.05, 1.6, w, 0.06, mat, math.atan2(dy, dx))
        s += 1.4

# ----------------------------------------------------------------------------- 场景布置
def town_block(bb, x, y, bw, bd, street):
    """一个老城街区：铺地，沿街两排联排民居（偶尔换成一座厅堂），院里一棵树；然后是院里的厢房、树和两头的院墙。
    前半段全局随机数的抽取顺序和原来写在 town() 里时一模一样。返回是否真的建了（压在大桥引桥下面的不建）。"""
    cx, cy = x + bw / 2, y + bd / 2
    # 压在大桥引桥下面的街区不建：照常走一遍（随机数和避让范围都不变，别处才不会跟着变），只是不出几何
    MUTE[0] = near_bridge(cx, cy)
    tb = B("Muted") if MUTE[0] else bb
    gz = max(ground(cx + sx * bw / 2, cy + sy * bd / 2) for sx in (-1, 1) for sy in (-1, 1))
    box(tb, cx, cy, gz - 0.35, bw + street * 0.8, bd + street * 0.8, 0.42, STONE)   # 街区铺地（含街道）
    keep(cx, cy, max(bw, bd) * 0.75)
    hall = random.random() < 0.12
    if hall:
        hall_jn(tb, cx, cy, random.uniform(3.2, 4.2), random.uniform(2.0, 2.6), 1.15, z0=gz + 0.07, double=random.random() < 0.5, stair=True)
    else:
        for row, sy in ((0, -1), (1, 1)):
            n = random.randint(3, 4)
            for k in range(n):
                w = bw / n - 0.5
                hx = x + w / 2 + 0.25 + k * (bw / n)
                hy = cy + sy * (bd / 2 - 1.3)
                hh = random.uniform(0.7, 1.15)
                house(hx, hy, w, random.uniform(1.8, 2.3), hh, 0.0 if random.random() < 0.85 else math.pi / 2)
        if random.random() < 0.7:
            plant(random.choice(["tree", "tree", "willow"]), cx + random.uniform(-2, 2), cy + random.uniform(-0.8, 0.8), random.uniform(1.1, 1.6), z=gz + 0.07)
    muted = MUTE[0]
    MUTE[0] = False
    if random.random() < 0.5:
        plant("tree", x + bw + street / 2, y + random.uniform(1, bd - 1), random.uniform(1.0, 1.4))
    if muted:
        return False
    # ---- 以下用这个街区自己的随机数状态
    st = random.getstate(); random.seed(int(round(cx * 211 + cy * 613)) + 5)
    z = gz + 0.07
    if not hall:
        used = []
        for i in range(random.randint(1, 3)):                    # 院里的厢房：把前后两排连成几进院子
            wx = cx + random.uniform(-1, 1) * (bw / 2 - 1.8)
            ww, wd, wh, sd = random.uniform(1.3, 1.7), random.uniform(2.4, 3.2), random.uniform(0.6, 0.85), random.randrange(1 << 30)
            if all(abs(wx - u) > 2.6 for u in used):
                _house(wx, cy, wd, ww, wh, math.pi / 2, random.Random(sd))
                used.append(wx)
        for i in range(random.randint(2, 4)):                    # 院里的树
            tx, ty = cx + random.uniform(-1, 1) * (bw / 2 - 1.0), cy + random.uniform(-1, 1) * 0.9
            kd, ss = random.random(), random.uniform(0.8, 1.2)
            if all(abs(tx - u) > 1.4 for u in used):
                plant("tree" if kd < 0.55 else ("ginkgo" if kd < 0.8 else "peach"), tx, ty, ss, z=z, force=True)
        for sx in (-1, 1):                                       # 街区两头的院墙和门楼
            xw = cx + sx * (bw / 2 + 0.06)
            box(bb, xw, cy, z - 0.05, 0.14, 4.3, 0.64, WHITE_WALL)
            box(bb, xw, cy, z + 0.59, 0.24, 4.4, 0.06, RIDGE)
            box(bb, xw + sx * 0.07, cy, z, 0.03, 0.5, 0.42, LATTICE)
            box(bb, xw, cy, z + 0.65, 0.44, 0.9, 0.07, RIDGE)
    random.setstate(st)
    return True

def xiaoqu_block(b, cx, cy, bw, bd, street):
    """多层住宅小区：三排朝南的板楼，排与排之间是带树的绿地，四周行道树，街上有车；偶尔换成一块街心公园。
    全部用调用前定好种子的全局随机数（调用方负责保存和恢复随机数状态）。"""
    gs = [ground(cx + sx * bw / 2, cy + sy * bd / 2) for sx in (-1, 1) for sy in (-1, 1)]
    gz, gb = max(gs), min(gs) - 0.45
    box(b, cx, cy, gz - 0.35, bw + street, bd + street, 0.4, ASPHALT)
    if gz - gb > 0.9:
        box(b, cx, cy, gb, bw + street - 0.1, bd + street - 0.1, gz - 0.35 - gb, STONE)
    box(b, cx, cy, gz + 0.05, bw - 0.8, bd - 0.8, 0.06, STONE)
    z = gz + 0.11
    hx, hy = bw / 2 - 0.4, bd / 2 - 0.4
    solid = []
    if random.random() < 0.2:
        # 街心公园：草地、十字石径、中间一座亭子、一圈树
        box(b, cx, cy, z, 2 * hx - 1.2, 2 * hy - 1.2, 0.04, LAWN)
        box(b, cx, cy, z, 2 * hx - 1.2, 0.7, 0.05, STONE)
        box(b, cx, cy, z, 0.7, 2 * hy - 1.2, 0.055, STONE)
        prism(b, cx, cy, z, 1.5, 0.06, STONE, n=12)
        pavilion_jn(b, cx, cy, 0.7, 0.85, n=6, z0=z + 0.06, roof=DARK_TILE)
        for i in range(22):
            tx, ty = cx + random.uniform(-1, 1) * (hx - 1.0), cy + random.uniform(-1, 1) * (hy - 1.0)
            kd, ss = random.random(), random.uniform(1.0, 1.5)
            if abs(tx - cx) > 0.8 and abs(ty - cy) > 0.8 and math.hypot(tx - cx, ty - cy) > 2.3:
                plant("tree" if kd < 0.45 else ("ginkgo" if kd < 0.65 else ("maple" if kd < 0.8 else "pine")), tx, ty, ss, z=z + 0.02, force=True)
    else:
        nf0, pit = random.randint(5, 7), (0.7 if random.random() < 0.45 else 0.0)
        for yo in (-3.7, 0.0, 3.7):
            xc = cx - hx + random.uniform(0.7, 1.2)
            while True:
                w, d, gap = random.uniform(3.0, 4.6), random.uniform(1.25, 1.5), random.uniform(0.7, 1.3)
                nf, pt, sd = max(4, nf0 + random.randint(-1, 0)), random.random() < pit, random.randrange(1 << 30)
                if xc + w > cx + hx - 0.7:
                    break
                lowrise(b, xc + w / 2, cy + yo, w, d, nf, z, random.Random(sd), pitched=pt)
                solid.append((xc, cy + yo - d / 2, xc + w, cy + yo + d / 2))
                xc += w + gap
        for yo in (-1.85, 1.85):                                 # 排与排之间的绿地
            box(b, cx, cy + yo, z, 2 * hx - 2.0, 1.15, 0.04, LAWN)
            m = int((2 * hx - 2.4) / 1.9)
            for k in range(m):
                tx = cx - hx + 1.2 + (2 * hx - 2.4) * (k + 0.5) / m + random.uniform(-0.3, 0.3)
                kd, ss = random.random(), random.uniform(0.8, 1.15)
                plant("tree" if kd < 0.6 else ("ginkgo" if kd < 0.85 else "maple"), tx, cy + yo, ss, z=z + 0.02, force=True)
    for (ln, fixed, along_x) in ((2 * hx, -hy + 0.3, True), (2 * hx, hy - 0.3, True), (2 * hy, -hx + 0.3, False), (2 * hy, hx - 0.3, False)):
        m = int(ln / 2.3)
        for k in range(m):
            u = -ln / 2 + ln * (k + 0.5) / m + random.uniform(-0.25, 0.25)
            px, py = (cx + u, cy + fixed) if along_x else (cx + fixed, cy + u)
            kd, ss = random.random(), random.uniform(0.72, 0.98)
            if not any(o[0] - 0.12 < px < o[2] + 0.12 and o[1] - 0.12 < py < o[3] + 0.12 for o in solid):
                plant("ginkgo" if kd < 0.4 else "tree", px, py, ss, z=gz + 0.09, force=True)
    for i in range(random.randint(6, 10)):
        side, u, lane = random.randrange(4), random.uniform(-1.0, 1.0), random.uniform(0.3, 1.25)
        if side < 2:
            car(b, cx + u * (bw / 2 - 0.5), cy + (-1 if side == 0 else 1) * (hy + lane), gz + 0.062, 0.0, random)
        else:
            car(b, cx + (-1 if side == 2 else 1) * (hx + lane), cy + u * (bd / 2 - 0.5), gz + 0.062, math.pi / 2, random)
    for s in (-1, 1):
        box(b, cx, cy + s * ((bd + street) / 2 - 0.035), gz + 0.04, bw + street - 0.6, 0.03, 0.014, ROAD_YELLOW)
        box(b, cx + s * ((bw + street) / 2 - 0.035), cy, gz + 0.04, 0.03, bd + street - 0.6, 0.0145, ROAD_YELLOW)

def grow_quarters(cap_town=9, cap_city=12, max_depth=3):
    """把空旷的平地补成城区：从已有的街区出发，往东西南北四个方向按原来的街区间距往外长，
    老城旁边长出老城街区，现代城区旁边长出多层住宅小区；只落在平坦、离江够远、不压任何已有东西的地方。
    新街区不登记 keep()（那会改动后面种树的随机数），范围记在 NEW_ZONES 里由 no_plant() 挡树；压在下面的已有的树拿掉。"""
    global N_PLANTS
    st = random.getstate()
    L = bridge_layout()["L"]
    solid_keep = [k for k in KEEP if not any(abs(k[0] - q["cx"]) < q["hx"] and abs(k[1] - q["cy"]) < q["hy"] for q in BLOCKS)]
    path_pts = []
    for pts in PATHS:
        for (a, c) in zip(pts[:-1], pts[1:]):
            m = max(1, int(math.hypot(c[0] - a[0], c[1] - a[1])))
            path_pts += [(a[0] + (c[0] - a[0]) * i / m, a[1] + (c[1] - a[1]) * i / m) for i in range(m + 1)]
    def clash(c):
        """和已有的街区重叠（贴着可以）。"""
        x0, y0, x1, y1 = c["cx"] - c["hx"] - 0.2, c["cy"] - c["hy"] - 0.2, c["cx"] + c["hx"] + 0.2, c["cy"] + c["hy"] + 0.2
        return any(x0 + 0.25 < q["cx"] + q["hx"] and q["cx"] - q["hx"] < x1 - 0.25 and y0 + 0.25 < q["cy"] + q["hy"] and q["cy"] - q["hy"] < y1 - 0.25
                   for q in BLOCKS)
    def site_ok(c, n=7):
        """这块地能不能建：平坦、离江和岛缘够远、不压已有的建筑、大桥、石矶和山径。"""
        x0, y0, x1, y1 = c["cx"] - c["hx"] - 0.2, c["cy"] - c["hy"] - 0.2, c["cx"] + c["hx"] + 0.2, c["cy"] + c["hy"] + 0.2
        zs = []
        for i in range(n):
            for j in range(n):
                px, py = x0 + (x1 - x0) * i / (n - 1), y0 + (y1 - y0) * j / (n - 1)
                if lake_depth(px, py) > -6.0 or isl_rho(px, py)[0] > 0.962:     # 离江、离岛缘都留一点余地
                    return False
                g = ground(px, py)
                if g > 1.6 or tower_sd(px, py) < 6.0:
                    return False
                zs.append(g)
                if any(math.hypot(px - kx, py - ky) < kr for (kx, ky, kr) in solid_keep):
                    return False
                s, off = bridge_so(px, py)
                if abs(off) < 4.5 and -54.0 < s < L + 48.0:
                    return False
        if max(zs) - min(zs) > 0.9 or isl_rho(c["cx"], c["cy"])[0] > 0.93:
            return False
        return not any(x0 < px < x1 and y0 < py < y1 for (px, py) in path_pts)
    bt, bc = B("Town"), B("City")
    n_new = {"town": 0, "city": 0}
    def build(c):
        global N_PLANTS
        zone = (c["cx"] - c["hx"] - 0.3, c["cy"] - c["hy"] - 0.3, c["cx"] + c["hx"] + 0.3, c["cy"] + c["hy"] + 0.3)
        for k, (px, py, ref) in enumerate(PLANT_REG):            # 压在下面的树拿掉
            if ref is not None and zone[0] < px < zone[2] and zone[1] < py < zone[3]:
                if WEB:
                    PLANTS[ref] = None
                else:
                    bpy.data.objects.remove(ref, do_unlink=True)
                PLANT_REG[k] = (px, py, None)
                N_PLANTS -= 1
        random.seed(int(round(c["cx"] * 389 + c["cy"] * 757)) + 21)
        n0 = len(KEEP)
        if c["kind"] == "town":
            town_block(bt, c["cx"] - c["bw"] / 2, c["cy"] - c["bd"] / 2, c["bw"], c["bd"], c["street"])
        else:
            xiaoqu_block(bc, c["cx"], c["cy"], c["bw"], c["bd"], c["street"])
        del KEEP[n0:]
        BLOCKS.append(c)
        NEW_ZONES.append(zone)
        n_new[c["kind"]] += 1
    # 第一轮：贴着已有街区，按原来的街区间距往四个方向长
    cap = {"town": cap_town, "city": cap_city}
    queue = [(q, 0) for q in list(BLOCKS)]
    while queue:
        q, depth = queue.pop(0)
        if depth >= max_depth:
            continue
        for (ox, oy) in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            if n_new[q["kind"]] >= cap[q["kind"]]:
                continue
            c = dict(q)
            c["cx"], c["cy"] = q["cx"] + ox * q["px"], q["cy"] + oy * q["py"]
            if clash(c) or not site_ok(c):
                continue
            build(c)
            queue.append((c, depth + 1))
    # 第二轮：见缝插针。网格对不上的空地（比如西南角）第一轮长不过去；每次挑离已有街区最近的一处，太孤立的不要
    proto = {}
    for q in BLOCKS:
        proto.setdefault(q["kind"], q)
    raster = []
    x0i, y0i, x1i, y1i = ISL
    for kind in ("town", "city"):
        yy = y0i + 8.0
        while kind in proto and yy < y1i - 8.0:
            xx = x0i + 8.0
            while xx < x1i - 8.0:
                c = dict(proto[kind]); c["cx"], c["cy"] = xx, yy
                if site_ok(c, 5):
                    raster.append(c)
                xx += 2.8
            yy += 2.8
    first = dict(n_new)
    extra = {"town": 5, "city": 3}
    while True:
        best = None
        for c in raster:
            if n_new[c["kind"]] - first[c["kind"]] >= extra[c["kind"]] or clash(c):
                continue
            gap = min(max(abs(c["cx"] - q["cx"]) - c["hx"] - q["hx"], abs(c["cy"] - q["cy"]) - c["hy"] - q["hy"]) for q in BLOCKS)
            if best is None or gap < best[0]:
                best = (gap, c)
        if best is None or best[0] > 14.0:
            break
        build(dict(best[1]))
    bt.build(); bc.build()
    random.setstate(st)
    print(f"[yc] new quarters: town {n_new['town']} ({first['town']} grown), city {n_new['city']} ({first['city']} grown); blocks total {len(BLOCKS)}")
    print("[yc] blocks: " + " ".join(f"{q['kind'][0]}({q['cx']:.1f},{q['cy']:.1f})" for q in BLOCKS))

FERRY_WAKES = []   # 渡轮的尾迹（船只那一段一起画）

def claim(x0, y0, x1, y1):
    """给新加的景物占一块地：以后这里不种树（NEW_ZONES，由 no_plant() 挡），已经种在这里的树拿掉。"""
    global N_PLANTS
    NEW_ZONES.append((x0, y0, x1, y1))
    for k, (px, py, ref) in enumerate(PLANT_REG):
        if ref is not None and x0 < px < x1 and y0 < py < y1:
            if WEB:
                PLANTS[ref] = None
            else:
                bpy.data.objects.remove(ref, do_unlink=True)
            PLANT_REG[k] = (px, py, None)
            N_PLANTS -= 1

def ferry(x, y, ang, L=5.0, W=1.5):
    """武汉轮渡：白船身、蓝腰线，两层客舱。"""
    b = B("Ferry")
    hull(b, L, W, 0.26, WHITE_HULL, BOAT_DECK)
    box(b, 0, 0, 0.26, L * 0.74, W * 0.88, 0.16, FERRY_BLUE)
    box(b, 0, 0, 0.42, L * 0.72, W * 0.84, 0.34, WHITE_HULL)
    box(b, 0, 0, 0.50, L * 0.72 + 0.03, W * 0.84 + 0.03, 0.14, LATTICE)
    box(b, 0.1, 0, 0.76, L * 0.5, W * 0.7, 0.3, WHITE_HULL)
    box(b, 0.1, 0, 0.83, L * 0.5 + 0.03, W * 0.7 + 0.03, 0.12, LATTICE)
    box(b, 0.1, 0, 1.06, L * 0.54, W * 0.76, 0.04, FERRY_BLUE)
    box(b, L * 0.2, 0, 1.1, 0.5, W * 0.45, 0.22, WHITE_HULL)
    prism(b, -L * 0.12, 0, 1.1, 0.1, 0.36, FERRY_BLUE, n=8)
    b.build(loc=(x, y, 0), rot=ang)
    FERRY_WAKES.append((x, y, ang, L, W))

def tube(b, pts, radii, mat, n=6):
    """沿折线扫出的圆管，每个点一个半径（鹤颈、蛇、胳膊）。"""
    P = [mathutils.Vector(q) for q in pts]
    if not isinstance(radii, (list, tuple)):
        radii = [radii] * len(P)
    v, u_prev = [], None
    for i, q in enumerate(P):
        d = (P[min(i + 1, len(P) - 1)] - P[max(i - 1, 0)]).normalized()
        u = d.cross(mathutils.Vector((0, 0, 1))) if u_prev is None else u_prev - d * u_prev.dot(d)
        if u.length < 1e-4:
            u = d.cross(mathutils.Vector((1, 0, 0)))
        u.normalize()
        w = d.cross(u).normalized()
        u_prev = u
        v += [tuple(q + (u * math.cos(2 * math.pi * k / n) + w * math.sin(2 * math.pi * k / n)) * radii[i]) for k in range(n)]
    f = [(i * n + k, i * n + (k + 1) % n, (i + 1) * n + (k + 1) % n, (i + 1) * n + k) for i in range(len(P) - 1) for k in range(n)]
    f.append(tuple(reversed(range(n))))
    f.append(tuple(range((len(P) - 1) * n, len(P) * n)))
    b.add(v, f, mat)

def spindle(b, p0, p1, r, mat, n=8, seg=6, pw=0.6):
    """两头收尖的纺锤体（鹤身、头）；pw 越小越接近椭球。"""
    P0, P1 = mathutils.Vector(p0), mathutils.Vector(p1)
    ts = [i / seg for i in range(seg + 1)]
    tube(b, [P0.lerp(P1, q) for q in ts], [max(r * math.sin(math.pi * q) ** pw, r * 0.14) for q in ts], mat, n=n)

def plate(b, pts, th, mat):
    """有厚度的薄板，轮廓是空间里的一圈点（翅膀、尾羽）。"""
    P = [mathutils.Vector(q) for q in pts]
    m = len(P)
    nv = mathutils.Vector((0, 0, 0))
    for i in range(m):
        a, c = P[i], P[(i + 1) % m]
        nv += mathutils.Vector(((a.y - c.y) * (a.z + c.z), (a.z - c.z) * (a.x + c.x), (a.x - c.x) * (a.y + c.y)))
    nv.normalize()
    v = [tuple(q + nv * th / 2) for q in P] + [tuple(q - nv * th / 2) for q in P]
    f = [(0, i, i + 1) for i in range(1, m - 1)] + [(m, m + i + 1, m + i) for i in range(1, m - 1)]
    f += [(i, i + m, (i + 1) % m + m, (i + 1) % m) for i in range(m)]
    b.add(v, f, mat)

def slab(b, pts, z0, z1, mat):
    """多边形的板（pts 逆时针）。"""
    n = len(pts)
    v = [(x, y, z0) for (x, y) in pts] + [(x, y, z1) for (x, y) in pts]
    f = [(i, (i + 1) % n, n + (i + 1) % n, n + i) for i in range(n)] + [tuple(range(n, 2 * n)), tuple(reversed(range(n)))]
    b.add(v, f, mat)

def bronze_crane(b, T, pose):
    """一只铜鹤。T(x, y, z) 把鹤自己的坐标（+x 是前，脚踩在 z = 0）换成世界坐标；pose: 'up' 昂首振翅，'down' 收翅平视。
    脖子、腿、喙都比真鹤粗得多：照真比例在成图里不到一个像素。"""
    def tb(pts, r, n=6):
        tube(b, [T(*q) for q in pts], r, BRONZE, n=n)
    def sp(p0, p1, r, **kw):
        spindle(b, T(*p0), T(*p1), r * T.s, BRONZE, **kw)
    def pl(pts, th):
        plate(b, [T(*q) for q in pts], th * T.s, BRONZE)
    R = lambda *rs: [q * T.s for q in rs]
    up = pose == "up"
    for s in (-1, 1):                                                               # 腿：膝盖往后弯
        tb([(0.03, s * 0.1, -0.05), (-0.06, s * 0.09, 0.30), (0.03, s * 0.08, 0.60)], R(0.07, 0.06, 0.07), n=5)
    if up:
        sp((-0.40, 0, 0.60), (0.34, 0, 0.90), 0.24)                                 # 身
        tb([(0.22, 0, 0.86), (0.39, 0, 1.08), (0.35, 0, 1.34), (0.28, 0, 1.56), (0.33, 0, 1.76)], R(0.12, 0.10, 0.085, 0.08, 0.08))   # 颈
        sp((0.24, 0, 1.74), (0.54, 0, 1.86), 0.12, pw=0.5)                          # 头
        tb([(0.46, 0, 1.84), (0.94, 0, 2.02)], R(0.06, 0.015), n=5)                 # 喙
        for s in (-1, 1):                                                           # 翅：举过背，向后上方张开
            dz = 0.16 if s > 0 else -0.22                                           # 两扇翅膀一高一低，从侧面看才分得开
            pl([(0.2, s * 0.14, 0.9), (-0.22, s * 0.14, 0.8), (-0.8, s * 0.4, 1.12 + dz * 0.4), (-1.18, s * 0.62, 1.92 + dz),
                (-0.42, s * 0.5, 1.58 + dz * 0.6)], 0.08)
    else:
        sp((-0.42, 0, 0.66), (0.34, 0, 0.78), 0.24)
        tb([(0.22, 0, 0.80), (0.42, 0, 1.00), (0.42, 0, 1.22), (0.36, 0, 1.40)], R(0.12, 0.10, 0.085, 0.08))
        sp((0.28, 0, 1.38), (0.60, 0, 1.44), 0.12, pw=0.5)
        tb([(0.52, 0, 1.42), (1.0, 0, 1.34)], R(0.06, 0.015), n=5)
        for s in (-1, 1):                                                           # 翅：收在身侧，翅尖搭到尾上
            pl([(0.24, s * 0.24, 0.86), (-0.3, s * 0.25, 0.84), (-0.8, s * 0.1, 0.5), (-0.3, s * 0.25, 0.58), (0.18, s * 0.25, 0.62)], 0.07)
    pl([(-0.2, 0.13, 0.74), (-0.2, -0.13, 0.74), (-0.66, -0.17, 0.42), (-0.78, 0, 0.32), (-0.66, 0.17, 0.42)], 0.06)   # 尾羽

def landmarks():
    """补几样真实存在的景物（都是往上加，不动布局；在补完新街区之后、撒树之前调用）。"""
    b = B("Landmarks")
    n0 = len(KEEP)
    XA, XB = TIER_X
    YB, YC = TIER_Y
    zc = TIER_C
    # ---- 胜像宝塔：公园里元代的白色喇嘛塔。放在台地 C 的西翼
    sx, sy = TOWER[0] - 6.0, YC + 1.25
    box(b, sx, sy, zc, 1.5, 1.5, 0.2, GRANITE)
    for k, (w, h) in enumerate(((1.24, 0.16), (1.04, 0.14), (0.86, 0.14))):
        box(b, sx, sy, zc + 0.2 + sum(hh for (_, hh) in ((1.24, 0.16), (1.04, 0.14), (0.86, 0.14))[:k]), w, w, h, MARBLE)
    z = zc + 0.64
    cone(b, sx, sy, z, 0.36, 0.46, 0.42, MARBLE, n=16, uv=False)                  # 覆钵
    cone(b, sx, sy, z + 0.42, 0.46, 0.24, 0.14, MARBLE, n=16, uv=False)
    box(b, sx, sy, z + 0.56, 0.36, 0.36, 0.12, MARBLE)
    cone(b, sx, sy, z + 0.68, 0.17, 0.06, 0.62, MARBLE, n=12, uv=False)           # 相轮
    for k in range(5):
        prism(b, sx, sy, z + 0.74 + k * 0.11, 0.185 - 0.024 * k, 0.03, FINIAL, n=12)
    prism(b, sx, sy, z + 1.30, 0.15, 0.035, FINIAL, n=12)                         # 伞盖
    prism(b, sx, sy, z + 1.335, 0.045, 0.2, FINIAL, n=8)
    # ---- 黄鹤归来铜雕：龟蛇背上两只黄鹤。放在台地 C 的东翼
    # 大小照沙盘里黄鹤楼的大小来定（真的铜雕高 5.1 米，是楼高的十分之一），不照 1 单位 = 12 米：那样在成图里只有十来个像素
    # 位置：台地 C 北边 1.5 宽是下来的台阶，铜雕只能放在台阶前面 2.5 宽的空地上，基座不能再大；往高里做
    cx_, cy_ = TOWER[0] + 6.0, YC + 1.2
    prism(b, cx_, cy_, zc, 1.12, 0.14, GRANITE, n=20)
    prism(b, cx_, cy_, zc + 0.14, 0.98, 0.3, MARBLE, n=20)
    z = zc + 0.44
    yaw = math.radians(45.0)                                                        # 龟头朝东北：从成图的视角看正好是侧面
    ca, sa = math.cos(yaw), math.sin(yaw)
    def SL(x, y, zz):                                                               # 铜雕自己的坐标 → 世界坐标
        return (cx_ + x * ca - y * sa, cy_ + x * sa + y * ca, z + zz)
    cone(b, cx_, cy_, z, 0.78, 0.74, 0.10, BRONZE, n=14, uv=False)                  # 龟甲
    cone(b, cx_, cy_, z + 0.10, 0.74, 0.50, 0.17, BRONZE, n=14, uv=False)
    cone(b, cx_, cy_, z + 0.27, 0.50, 0.18, 0.09, BRONZE, n=14, uv=False)
    tube(b, [SL(0.6, 0, 0.12), SL(0.92, 0, 0.26), SL(1.10, 0, 0.40)], [0.15, 0.13, 0.12], BRONZE)   # 龟颈和龟头
    spindle(b, SL(1.0, 0, 0.38), SL(1.36, 0, 0.52), 0.17, BRONZE, pw=0.5)
    for (lx_, ly_) in ((0.5, 0.52), (0.5, -0.52), (-0.5, 0.52), (-0.5, -0.52)):     # 四只脚
        spindle(b, SL(lx_ * 0.9, ly_ * 0.9, 0.1), SL(lx_ * 1.7, ly_ * 1.7, 0.03), 0.14, BRONZE)
    snake = []
    for k in range(17):                                                             # 蛇：在龟甲上盘一圈多，尾巴在外，头从龟尾那边昂起来
        a_ = math.pi / 2 + 2.5 * math.pi * k / 16
        r_ = 0.78 - 0.22 * k / 16
        snake.append(SL(r_ * math.cos(a_), r_ * math.sin(a_), 0.12 + 0.2 * k / 16))
    snake += [SL(-0.66, -0.12, 0.52), SL(-0.72, -0.06, 0.74), SL(-0.6, 0.0, 0.86)]
    tube(b, snake, [0.03] + [0.07] * (len(snake) - 1), BRONZE)
    spindle(b, SL(-0.68, -0.02, 0.84), SL(-0.42, 0.04, 0.9), 0.1, BRONZE, pw=0.5)
    for (ox, oy, oz, sc, flip, pose) in ((-0.32, 0.16, 0.30, 1.15, 1, "up"), (0.58, -0.2, 0.17, 0.9, 1, "down")):
        def T(x, y, zz, ox=ox, oy=oy, oz=oz, sc=sc, flip=flip):
            return SL(ox + flip * sc * x, oy + flip * sc * y, oz + sc * zz)
        T.s = sc
        bronze_crane(b, T, pose)
    # ---- 武汉长江大桥建成纪念碑：武昌桥头江边的观景平台上
    mx, my = -10.0, -34.2
    gz = ground(mx, my)
    claim(mx - 1.9, my - 1.9, mx + 1.9, my + 1.9)
    box(b, mx, my, gz - 0.6, 2.4, 2.4, 0.82, GRANITE)
    zt = gz + 0.22
    rail(b, [(mx - 1.1, my - 1.1), (mx + 1.1, my - 1.1), (mx + 1.1, my + 1.1), (mx - 1.1, my + 1.1)], zt, step=0.55, mat=WHITE_WALL, post=0.3)
    box(b, mx, my, zt, 0.9, 0.9, 0.16, GRANITE)
    box(b, mx, my, zt + 0.16, 0.66, 0.66, 0.32, MARBLE)
    prism(b, mx, my, zt + 0.48, 0.2, 2.1, MARBLE, n=8, phase=math.pi / 8)
    box(b, mx, my, zt + 2.58, 0.56, 0.56, 0.12, MARBLE)
    prism(b, mx, my, zt + 2.70, 0.13, 0.26, FINIAL, n=8)
    # ---- 红楼前的孙中山铜像和首义广场一角
    # 广场从红楼门前铺到大道的人行道边（南沿和大道平行，越往东越宽）；铜像离开红楼的墙一段，
    # 从成图的视角看背后是浅色的铺地：原来贴着墙，深色的铜像叠在深色的屋顶上，看不出来
    px0, px1, yn = 25.5, 35.0, -37.9
    def yedge(x):                                                                   # 广场南沿：离大桥轴线 1.6（人行道外沿是 1.5）
        y = yn
        while abs(bridge_so(x, y - 0.05)[1]) > 1.6 and y > -46.0:
            y -= 0.05
        return y
    for k in range(5):                                                              # 占地：分成五条，贴着斜的南沿
        xa, xb = px0 + (px1 - px0) * k / 5, px0 + (px1 - px0) * (k + 1) / 5
        claim(xa - (0.2 if k == 0 else 0.0), yedge((xa + xb) / 2) - 0.1, xb + (0.2 if k == 4 else 0.0), yn + 0.2)
    quad = [(px0, yedge(px0)), (px1, yedge(px1)), (px1, yn), (px0, yn)]
    gz = max(ground(x, y) for (x, y) in quad + [((px0 + px1) / 2, yedge((px0 + px1) / 2)), ((px0 + px1) / 2, yn)])
    slab(b, quad, gz - 0.8, gz + 0.06, STONE)
    zt = gz + 0.06
    stx, sty = 30.0, -40.7                                                          # 和红楼的大门对正
    # 铜像西北面（从成图的视角看是它的背后）到红楼墙根铺一片白石板，深色的人像衬在上面
    slab(b, [(26.6, yedge(26.6) + 0.12), (31.5, yedge(31.5) + 0.12), (31.5, yn - 0.06), (26.6, yn - 0.06)], zt, zt + 0.05, MARBLE)
    box(b, 33.4, yn - 0.8, zt, 2.6, 1.1, 0.04, LAWN)
    for s in (-1, 1):
        prism(b, stx + s * 2.3, sty, zt, 0.035, 2.4, STEEL, n=6)                    # 旗杆
        box(b, stx + s * 2.3 + 0.22, sty, zt + 2.02, 0.4, 0.025, 0.28, BOAT_RED)
    z = zt + 0.05
    box(b, stx, sty, z, 1.5, 1.5, 0.12, GRANITE)                                    # 基座：灰石的，矮一些，人像才显得大
    box(b, stx, sty, z + 0.12, 1.2, 1.2, 0.10, GRANITE)
    box(b, stx, sty, z + 0.22, 0.8, 0.8, 0.5, GRANITE)
    box(b, stx, sty, z + 0.72, 0.92, 0.92, 0.07, GRANITE)
    z += 0.79
    f = 1.3                                                                         # 人像高约 1.6：和黄鹤楼一样是夸大的，照比例只有三四个像素
    cone(b, stx, sty, z, 0.23 * f, 0.16 * f, 0.66 * f, BRONZE, n=10, uv=False)      # 长袍
    cone(b, stx, sty, z + 0.66 * f, 0.17 * f, 0.21 * f, 0.26 * f, BRONZE, n=10, uv=False)   # 马褂
    cone(b, stx, sty, z + 0.92 * f, 0.21 * f, 0.07 * f, 0.08 * f, BRONZE, n=10, uv=False)   # 肩
    prism(b, stx, sty, z + 1.00 * f, 0.055 * f, 0.05 * f, BRONZE, n=8)
    spindle(b, (stx, sty, z + 1.03 * f), (stx, sty, z + 1.27 * f), 0.105 * f, BRONZE, pw=0.5)   # 头
    def FP(x, y, zz):
        return (stx + x * f, sty + y * f, z + zz * f)
    tube(b, [FP(-0.2, 0, 0.94), FP(-0.26, -0.03, 0.66), FP(-0.25, -0.08, 0.42)], [0.06 * f, 0.055 * f, 0.05 * f], BRONZE)   # 左臂垂着
    tube(b, [FP(0.2, 0, 0.94), FP(0.28, -0.06, 0.7), FP(0.28, -0.2, 0.56)], [0.06 * f, 0.055 * f, 0.05 * f], BRONZE)        # 右手拄杖
    rod(b, FP(0.28, -0.22, 0.56), FP(0.31, -0.26, 0.01), 0.03 * f, BRONZE)
    # ---- 对岸的晴川饭店：汉阳江边的白色高层
    hx_, hy_ = -47.0, 20.0
    claim(hx_ - 3.6, hy_ - 2.8, hx_ + 3.6, hy_ + 2.8)
    gz = max(ground(hx_ + sx_ * 3.2, hy_ + sy_ * 2.4) for sx_ in (-1, 1) for sy_ in (-1, 1))
    box(b, hx_, hy_, gz - 0.5, 6.6, 5.0, 0.56, STONE)
    z0 = gz + 0.06
    box(b, hx_, hy_ - 0.3, z0, 5.2, 3.0, 0.8, CONCRETE)                             # 裙楼
    box(b, hx_, hy_ - 0.3, z0 + 0.1, 5.24, 3.04, 0.26, GLASS)
    box(b, hx_, hy_ - 0.3, z0 + 0.48, 5.24, 3.04, 0.2, GLASS)
    box(b, hx_, hy_ - 0.3, z0 + 0.8, 5.3, 3.1, 0.05, FLATROOF)
    tw, td, H, nf = 3.4, 1.5, 7.2, 18
    fh = H / nf
    box(b, hx_, hy_, z0, tw, td, H, WHITE_WALL)
    for k in range(2, nf):
        box(b, hx_, hy_, z0 + k * fh + 0.1, tw + 0.03, td + 0.03, fh * 0.46, GLASS)
    _face_cols(b, hx_, hy_, tw, td, WHITE_WALL, 0.6, 0.18, 0.035, z0, z0 + H, True)
    _roof(b, hx_, hy_, z0 + H, tw, td, WHITE_WALL, random.Random(88), 1)
    box(b, hx_, hy_, z0 + H + 0.05, 1.6, 0.9, 0.5, WHITE_WALL)
    prism(b, hx_ + 0.3, hy_, z0 + H + 0.55, 0.035, 1.3, STEEL, n=6)
    st = random.getstate(); random.seed(1225)                                       # 种树要抽随机数：用自己的状态，不动全局的
    for (tx, ty) in ((hx_ - 2.9, hy_ + 2.0), (hx_ + 2.9, hy_ + 2.0), (hx_ - 2.9, hy_ - 2.1), (hx_ + 2.9, hy_ - 2.1)):
        plant("tree", tx, ty, 1.0, z=z0, force=True)
    random.setstate(st)
    # ---- 轮渡：两岸各一座趸船码头，江上两条渡轮
    yy = 40.0                                                                       # 再往南的航线从成图的视角看正好被黄鹤楼挡住
    xe = max(x / 4.0 for x in range(-240, 160) if lake_depth(x / 4.0, yy) > 0.0)   # 东岸水边
    ux, uy = -0.949, 0.316                                                          # 垂直于江流、指向对岸
    t_far = 1.0
    while lake_depth(xe + ux * (t_far + 1.0), yy + uy * (t_far + 1.0)) > 0.0 and t_far < 80.0:
        t_far += 0.25
    for (tb, sgn) in ((0.0, 1), (t_far, -1)):
        # 趸船在离岸 1.8 的水里，栈桥接到岸上，岸上一座蓝顶的候船室
        wx, wy = xe + ux * (tb + sgn * 1.8), yy + uy * (tb + sgn * 1.8)
        ang = math.atan2(uy, ux) + math.pi / 2
        rbox(b, wx, wy, -0.12, 3.4, 1.1, 0.36, RIDGE, ang)
        rbox(b, wx, wy, 0.24, 3.3, 1.0, 0.03, BOAT_DECK, ang)
        rbox(b, wx, wy, 0.27, 2.2, 0.66, 0.36, WHITE_HULL, ang)
        rbox(b, wx, wy, 0.63, 2.5, 0.86, 0.05, FERRY_BLUE, ang)
        lx, ly = xe + ux * (tb - sgn * 1.4), yy + uy * (tb - sgn * 1.4)
        lz = ground(lx, ly)
        rod(b, (wx, wy, 0.27), (lx, ly, lz + 0.05), 0.14, STEEL)
        hx2, hy2 = xe + ux * (tb - sgn * 2.5), yy + uy * (tb - sgn * 2.5)
        claim(hx2 - 1.5, hy2 - 1.5, hx2 + 1.5, hy2 + 1.5)
        hz = ground(hx2, hy2)
        rbox(b, hx2, hy2, hz - 0.3, 2.0, 1.2, 0.36, GRANITE, ang)
        rbox(b, hx2, hy2, hz + 0.06, 1.7, 0.9, 0.5, WHITE_WALL, ang)
        rbox(b, hx2, hy2, hz + 0.2, 1.72, 0.92, 0.2, GLASS, ang)
        rbox(b, hx2, hy2, hz + 0.56, 2.0, 1.2, 0.06, FERRY_BLUE, ang)
    ferry(xe + ux * t_far * 0.36, yy + uy * t_far * 0.36, math.atan2(uy, ux))
    ferry(xe + ux * t_far * 0.70 - 0.6, yy + uy * t_far * 0.70 - 1.9, math.atan2(-uy, -ux))
    del KEEP[n0:]
    b.build()
    print(f"[yc] landmarks: ferry line from ({xe:.1f}, {yy:.1f}), width {t_far:.1f}")

# ----------------------------------------------------------------------------- 路网和地块：把空草地填成城市
# 原来每个街区是单独摆在草坪上的一块垫子，互相不连；大片平地是空草地。
# urban_plan() 只做规划（纯计算，不出几何）：在 2 × 2 的格子上找路把各片街区连起来，再沿路摆地块。
UG = 2.0                                  # 路网格子的边长：一条路宽一格（车行道加两侧人行道）
URBAN_KINDS = (                           # 地块：(种类, 宽几格, 深几格, 最多几块, 同类最小间距, 是否必须临街)
    ("school", 7, 5, 3, 44.0, True), ("plaza", 4, 4, 3, 50.0, True), ("park", 6, 5, 6, 24.0, False), ("courts", 4, 3, 4, 34.0, True),
    ("parking", 3, 3, 6, 20.0, True), ("shops", 5, 2, 8, 12.0, True), ("park", 5, 4, 8, 17.0, False), ("nursery", 5, 3, 3, 40.0, False),
    ("shops", 3, 2, 6, 9.0, True), ("park", 4, 3, 10, 13.0, False))

def urban_plan(seed=2031):
    rs = random.Random(seed)
    X0, Y0, X1, Y1 = ISL
    NX, NY = int((X1 - X0) / UG), int((Y1 - Y0) / UG)
    BL = bridge_layout()["L"]
    rects = [(q["cx"] - q["hx"], q["cy"] - q["hy"], q["cx"] + q["hx"], q["cy"] + q["hy"]) for q in BLOCKS]
    solid_keep = [k for k in KEEP if not any(r[0] < k[0] < r[2] and r[1] < k[1] < r[3] for r in rects)]
    zones = [(z[0] + 0.3, z[1] + 0.3, z[2] - 0.3, z[3] - 0.3) for z in NEW_ZONES]     # 新街区登记的范围比街区大 0.3
    path_pts = []
    for pts in PATHS:
        for (a, c) in zip(pts[:-1], pts[1:]):
            m = max(1, int(math.hypot(c[0] - a[0], c[1] - a[1]) * 2))
            path_pts += [(a[0] + (c[0] - a[0]) * i / m, a[1] + (c[1] - a[1]) * i / m) for i in range(m + 1)]
    def cell_rect(i, j):
        return (X0 + i * UG, Y0 + j * UG, X0 + (i + 1) * UG, Y0 + (j + 1) * UG)
    memo = {}
    def cell_ok(i, j):
        """这一格能不能修路、摆地块：平坦的干地，不压街区、建筑、大桥、石矶和山径。"""
        if (i, j) in memo:
            return memo[(i, j)]
        ok = 0 <= i < NX and 0 <= j < NY
        if ok:
            a, c, e, f = cell_rect(i, j)
            zs = []
            for px in (a, (a + e) / 2, e):
                for py in (c, (c + f) / 2, f):
                    if isl_rho(px, py)[0] > 0.955 or lake_depth(px, py) > -5.6 or tower_sd(px, py) < 5.0:
                        ok = False; break
                    g = ground(px, py)
                    s, off = bridge_so(px, py)
                    if g > 1.5 or (abs(off) < 1.7 and -51.5 < s < BL + 48.0):
                        ok = False; break
                    if any(math.hypot(px - kx, py - ky) < kr for (kx, ky, kr) in solid_keep):
                        ok = False; break
                    zs.append(g)
                if not ok:
                    break
            if ok and max(zs) - min(zs) > 0.45:
                ok = False
            if ok and any(a < r[2] - 0.01 and r[0] + 0.01 < e and c < r[3] - 0.01 and r[1] + 0.01 < f for r in rects):
                ok = False
            if ok and any(a < z[2] and z[0] < e and c < z[3] and z[1] < f for z in zones):
                ok = False
            if ok and any(a - 0.5 < px < e + 0.5 and c - 0.5 < py < f + 0.5 for (px, py) in path_pts):
                ok = False
        memo[(i, j)] = ok
        return ok

    # ---- 街区连成片（垫板挨着的算一片），每片四周能接路的格子（路口）
    par = list(range(len(rects)))
    def find(a):
        while par[a] != a:
            par[a] = par[par[a]]; a = par[a]
        return a
    for a in range(len(rects)):
        for c in range(a):
            ra, rc = rects[a], rects[c]
            if ra[0] < rc[2] + 0.7 and rc[0] < ra[2] + 0.7 and ra[1] < rc[3] + 0.7 and rc[1] < ra[3] + 0.7:
                par[find(a)] = find(c)
    ports = {}                                                   # 格子 → (街区下标, 方向, 垫板边的坐标)：从这一格朝这个方向走，不到一格就是街区
    cl_ports = {}
    for k, r in enumerate(rects):
        for (side, edge) in (("E", r[2]), ("W", r[0]), ("N", r[3]), ("S", r[1])):
            if side == "E":
                i = int(math.ceil((edge - X0) / UG - 1e-6)); cand = [(i, j) for j in range(NY)]
            elif side == "W":
                i = int(math.floor((edge - X0) / UG + 1e-6)) - 1; cand = [(i, j) for j in range(NY)]
            elif side == "N":
                j = int(math.ceil((edge - Y0) / UG - 1e-6)); cand = [(i, j) for i in range(NX)]
            else:
                j = int(math.floor((edge - Y0) / UG + 1e-6)) - 1; cand = [(i, j) for i in range(NX)]
            for (i, j) in cand:
                a, c, e, f = cell_rect(i, j)
                inside = (c >= r[1] + 0.5 and f <= r[3] - 0.5) if side in "EW" else (a >= r[0] + 0.5 and e <= r[2] - 0.5)
                if inside and cell_ok(i, j) and (i, j) not in ports:
                    ports[(i, j)] = (k, {"E": "W", "W": "E", "N": "S", "S": "N"}[side], edge)
                    cl_ports.setdefault(find(k), set()).add((i, j))
    clusters = sorted(cl_ports, key=lambda q: -len(cl_ports[q]))

    road = set()
    DIRS = ((1, 0), (-1, 0), (0, 1), (0, -1))
    def route(sources, targets, limit=1e9):
        """从 sources 里任一格到 targets 里任一格的最省的路：已有的路几乎不要钱，拐弯和贴着别的路并排走要加钱。"""
        import heapq
        dist, prev, heap = {}, {}, []
        for c in sources:
            for d in range(4):
                dist[(c, d)] = 0.0
                heapq.heappush(heap, (0.0, c, d))
        while heap:
            g, c, d = heapq.heappop(heap)
            if g > dist.get((c, d), 1e18) + 1e-9:
                continue
            if c in targets and g > 0:
                out = [c]
                st = (c, d)
                while st in prev:
                    st = prev[st]; out.append(st[0])
                return g, out[::-1]
            if g > limit:
                return None
            for nd, (dx, dy) in enumerate(DIRS):
                n = (c[0] + dx, c[1] + dy)
                if not cell_ok(*n):
                    continue
                step = 0.2 if n in road else 1.0
                if nd != d:
                    step += 1.6
                if n not in road:
                    for (px, py) in ((-dy, dx), (dy, -dx)):                     # 和已有的路并排
                        w = (n[0] + px, n[1] + py)
                        if w in road and w != c:
                            step += 2.5
                g2 = g + step
                if g2 < dist.get((n, nd), 1e18):
                    dist[(n, nd)] = g2
                    prev[(n, nd)] = (c, d)
                    heapq.heappush(heap, (g2, n, nd))
        return None

    # ---- 滨江路的接口：离滨江路最近的一排格子，朝江的方向再走不到两格就是滨江路
    river_ports = {}
    for i in range(NX):
        for j in range(NY):
            if not cell_ok(i, j):
                continue
            a, c, e, f = cell_rect(i, j)
            cx, cy = (a + e) / 2, (c + f) / 2
            best = max(DIRS, key=lambda q: lake_depth(cx + q[0] * UG, cy + q[1] * UG))
            px, py = cx + best[0] * UG, cy + best[1] * UG
            if lake_depth(px, py) > -6.4 and not cell_ok(i + best[0], j + best[1]) and best[1] == 0:
                # 滨江路中线在 lake_depth = -4.5：两条边各自量到中线
                ends = []
                for yy in (c, f):
                    t = 0.0
                    while lake_depth(cx + best[0] * (UG / 2 + t), yy) < -4.5 and t < 3.6:
                        t += 0.05
                    ends.append(t)
                qx, qy = cx + best[0] * (UG / 2 + max(ends)), cy
                if max(ends) < 3.55 and isl_rho(qx, qy)[0] < 0.97 and ground(qx, qy) < 2.0 and tower_sd(qx, qy) > 4.6 \
                        and not any(math.hypot(qx - kx, qy - ky) < kr for (kx, ky, kr) in solid_keep):
                    river_ports[(i, j)] = (best, ends)

    # ---- 先连成树：从最大的一片出发，每次把离已连部分最近的一片接上；接不上的（隔着江）另起一棵
    links = []
    todo = list(clusters)
    comps = []
    while todo:
        comp = [todo.pop(0)]
        grown = True
        while grown and todo:
            grown = False
            src = set(road)
            for q in comp:
                src |= cl_ports[q]
            tg = {}
            for q in todo:
                for c in cl_ports[q]:
                    tg[c] = q
            got = route(src, set(tg))
            if got:
                g, cells = got
                road.update(cells)
                q = tg[cells[-1]]
                links.append(("tree", cells))
                comp.append(q); todo.remove(q)
                grown = True
        comps.append(comp)

    # ---- 再补环：挨得近、却要绕远的两片之间直接修一条
    def gap(qa, qb):
        best = 1e9
        for a in range(len(rects)):
            if find(a) != qa:
                continue
            for c in range(len(rects)):
                if find(c) != qb:
                    continue
                ra, rc = rects[a], rects[c]
                best = min(best, max(ra[0] - rc[2], rc[0] - ra[2], 0.0) + max(ra[1] - rc[3], rc[1] - ra[3], 0.0))
        return best
    pairs = sorted((gap(a, c), a, c) for k, a in enumerate(clusters) for c in clusters[:k])
    n_loop = 0
    for (gp, a, c) in pairs:
        if gp > 40.0 or n_loop >= 9:
            break
        got = route(cl_ports[a], cl_ports[c])
        if not got:
            continue
        g, cells = got
        new = [q for q in cells if q not in road]
        if 3 <= len(new) <= gp / UG * 1.3 + 4:
            road.update(cells)
            links.append(("loop", cells))
            n_loop += 1

    # ---- 接滨江路
    def attach(cands, n_max, spacing, max_new):
        used = []
        for _ in range(n_max):
            tg = set(c for c in cands if all(math.hypot(c[0] - u[0], c[1] - u[1]) * UG > spacing for u in used))
            src = set(road)
            for q in clusters:
                src |= cl_ports[q]
            got = route(src, tg, limit=max_new * 1.6 + 8) if tg else None
            if not got:
                break
            g, cells = got
            if len([q for q in cells if q not in road]) > max_new:
                break
            road.update(cells)
            used.append(cells[-1])
            links.append(("attach", cells))
        return used
    river_used = attach(river_ports, 9, 30.0, 12)

    # ---- 路口：路的端头是街区接口的，补一小段接到垫板上；路边到街区之间不到一格的缝，铺成人行道
    stubs = []                                                   # (x0, y0, x1, y1, 朝向, 街区下标, 'road' 或 'pave')
    ends = set()
    for (kind, cells) in links:
        for c in (cells[0], cells[-1]):
            if c in ports:
                ends.add(c)
    for c in sorted(road):
        a, cc, e, f = cell_rect(*c)
        for (dx, dy, side) in ((1, 0, "E"), (-1, 0, "W"), (0, 1, "N"), (0, -1, "S")):
            n = (c[0] + dx, c[1] + dy)
            if n in road or cell_ok(*n):
                continue
            na, nc, ne, nf = cell_rect(*n)
            for k, r in enumerate(rects):
                if not (na < r[2] - 0.01 and r[0] + 0.01 < ne and nc < r[3] - 0.01 and r[1] + 0.01 < nf):
                    continue
                if side == "E" and r[0] > e - 0.01 and cc >= r[1] - 0.01 and f <= r[3] + 0.01:
                    rr = (e, cc, r[0], f)
                elif side == "W" and r[2] < a + 0.01 and cc >= r[1] - 0.01 and f <= r[3] + 0.01:
                    rr = (r[2], cc, a, f)
                elif side == "N" and r[1] > f - 0.01 and a >= r[0] - 0.01 and e <= r[2] + 0.01:
                    rr = (a, f, e, r[1])
                elif side == "S" and r[3] < cc + 0.01 and a >= r[0] - 0.01 and e <= r[2] + 0.01:
                    rr = (a, r[3], e, cc)
                else:
                    continue
                is_port = c in ends and ports.get(c, (None, None))[0] == k and ports[c][1] == side
                if rr[2] - rr[0] > 0.02 and rr[3] - rr[1] > 0.02:
                    stubs.append(rr + (side, k, "road" if is_port else "pave", c))
                elif is_port:
                    stubs.append(rr + (side, k, "open", c))         # 正好贴着：没有缝，只是这一边不做人行道
                break

    # ---- 地块：沿路摆，一边贴着路
    used = {}
    parcels = []
    def free(i, j):
        return cell_ok(i, j) and (i, j) not in road and (i, j) not in used
    street = set(road)                                           # 临街：挨着路，或者挨着街区（街区垫板的外沿就是街道）
    for i in range(-1, NX + 1):
        for j in range(-1, NY + 1):
            if (i, j) not in road and not cell_ok(i, j):
                a, c, e, f = cell_rect(i, j)
                if any(a < r[2] - 0.01 and r[0] + 0.01 < e and c < r[3] - 0.01 and r[1] + 0.01 < f for r in rects):
                    street.add((i, j))
    def touch(i, j, w, h):
        sides = {"S": 0, "N": 0, "W": 0, "E": 0}
        for k in range(w):
            if (i + k, j - 1) in street: sides["S"] += 1
            if (i + k, j + h) in street: sides["N"] += 1
        for k in range(h):
            if (i - 1, j + k) in street: sides["W"] += 1
            if (i + w, j + k) in street: sides["E"] += 1
        return sides
    for (kind, w0, h0, n_max, spacing, need_front) in URBAN_KINDS:
        cands = []
        for (w, h) in ((w0, h0), (h0, w0)):
            for i in range(NX - w):
                for j in range(NY - h):
                    if not all(free(i + u, j + v) for u in range(w) for v in range(h)):
                        continue
                    sides = touch(i, j, w, h)
                    front = max(sides, key=lambda q: sides[q] / (w if q in "SN" else h))
                    frac = sides[front] / (w if front in "SN" else h)
                    if need_front and frac < 0.6:
                        continue
                    if kind in ("shops",) and (w if front in "SN" else h) < max(w, h):
                        continue                                      # 商铺的长边贴路
                    cands.append((sum(sides.values()) + rs.random() * (2.0 if need_front else 6.0), i, j, w, h, front))
        cands.sort(reverse=True)
        n = 0
        for (sc, i, j, w, h, front) in cands:
            if n >= n_max:
                break
            if not all(free(i + u, j + v) for u in range(w) for v in range(h)):
                continue
            cx, cy = X0 + (i + w / 2) * UG, Y0 + (j + h / 2) * UG
            if any(p["kind"] == kind and math.hypot(p["cx"] - cx, p["cy"] - cy) < spacing for p in parcels):
                continue
            for u in range(w):
                for v in range(h):
                    used[(i + u, j + v)] = len(parcels)
            parcels.append({"kind": kind, "i": i, "j": j, "w": w, "h": h, "front": front, "cx": cx, "cy": cy,
                            "x0": X0 + i * UG, "y0": Y0 + j * UG, "x1": X0 + (i + w) * UG, "y1": Y0 + (j + h) * UG})
            n += 1
    return {"road": road, "links": links, "stubs": stubs, "ports": ports, "river": {c: river_ports[c] for c in river_used}, "parcels": parcels, "used": used, "cell_ok": cell_ok, "cell_rect": cell_rect,
            "rects": rects, "NX": NX, "NY": NY, "comps": comps, "street": street}

def urban_fill():
    """路网和地块的几何：路面、路口、行道树、车，学校、球场、停车场、广场、商铺、公园、苗圃，再在剩下的空地上种成片的树。
    全部用自己的随机数状态；占地用 claim() 记进 NEW_ZONES（已有的树拿掉），不登记 keep()。在撒树之前调用。"""
    st = random.getstate()
    plan = urban_plan()
    random.seed(2032)
    n0, np0 = len(KEEP), N_PLANTS
    b = B("Urban")
    road, cell_rect, cell_ok, used, parcels = plan["road"], plan["cell_rect"], plan["cell_ok"], plan["used"], plan["parcels"]
    X0, Y0 = ISL[0], ISL[1]
    hz = {}
    def HC(i, j):                                                # 格子角点上的路面高度
        if (i, j) not in hz:
            hz[(i, j)] = surface(X0 + i * UG, Y0 + j * UG) + 0.08
        return hz[(i, j)]
    def pad_top(k):                                              # 街区垫板的顶面
        q = BLOCKS[k]
        gz = max(ground(q["cx"] + sx * q["bw"] / 2, q["cy"] + sy * q["bd"] / 2) for sx in (-1, 1) for sy in (-1, 1))
        return gz + (0.07 if q["kind"] == "town" else 0.05)

    SW = 0.3                                                     # 人行道的宽
    def road_rect(x0, y0, x1, y1, hf, edges, corners=(), line=None, mat=ASPHALT):
        """一块路面，高度由 hf(x, y) 给。edges 里的边做人行道和侧面的裙边；corners 里的角补一小块人行道（拐弯的内角）。
        人行道和车行道是同一张面上不同材质的格子，互不重叠（重叠的同高面会渲染成黑块）。"""
        xs, ys = [x0], [y0]
        hw = ("W" in edges or "SW" in corners or "NW" in corners) and x1 - x0 > 2 * SW + 0.1
        he = ("E" in edges or "SE" in corners or "NE" in corners) and x1 - x0 > 2 * SW + 0.1
        hs = ("S" in edges or "SW" in corners or "SE" in corners) and y1 - y0 > 2 * SW + 0.1
        hn = ("N" in edges or "NW" in corners or "NE" in corners) and y1 - y0 > 2 * SW + 0.1
        if hw: xs.append(x0 + SW)
        if he: xs.append(x1 - SW)
        if hs: ys.append(y0 + SW)
        if hn: ys.append(y1 - SW)
        xs.append(x1); ys.append(y1)
        for a in range(len(xs) - 1):
            for c in range(len(ys) - 1):
                iw, ie, i_s, i_n = hw and a == 0, he and a == len(xs) - 2, hs and c == 0, hn and c == len(ys) - 2
                pave = ((iw and "W" in edges) or (ie and "E" in edges) or (i_s and "S" in edges) or (i_n and "N" in edges)
                        or (iw and i_s and "SW" in corners) or (ie and i_s and "SE" in corners)
                        or (iw and i_n and "NW" in corners) or (ie and i_n and "NE" in corners))
                xa, xb, ya, yb = xs[a], xs[a + 1], ys[c], ys[c + 1]
                b.add([(xa, ya, hf(xa, ya)), (xb, ya, hf(xb, ya)), (xb, yb, hf(xb, yb)), (xa, yb, hf(xa, yb))], [(0, 1, 2, 3)], STONE if pave else mat)
        dn = 0.5
        for sd in edges:                                         # 裙边：盖住路面和地面之间的缝
            if sd == "W": q = [(x0, y0), (x0, y1)]
            elif sd == "E": q = [(x1, y1), (x1, y0)]
            elif sd == "S": q = [(x1, y0), (x0, y0)]
            else: q = [(x0, y1), (x1, y1)]
            (ax, ay), (cx, cy) = q
            b.add([(ax, ay, hf(ax, ay)), (cx, cy, hf(cx, cy)), (cx, cy, hf(cx, cy) - dn), (ax, ay, hf(ax, ay) - dn)], [(0, 1, 2, 3)], STONE)
        if line == "x":
            ym = (y0 + y1) / 2
            b.add([(x0, ym - 0.035, hf(x0, ym) + 0.012), (x1, ym - 0.035, hf(x1, ym) + 0.012), (x1, ym + 0.035, hf(x1, ym) + 0.012), (x0, ym + 0.035, hf(x0, ym) + 0.012)], [(0, 1, 2, 3)], ROAD_YELLOW)
        elif line == "y":
            xm = (x0 + x1) / 2
            b.add([(xm - 0.035, y0, hf(xm, y0) + 0.012), (xm + 0.035, y0, hf(xm, y0) + 0.012), (xm + 0.035, y1, hf(xm, y1) + 0.012), (xm - 0.035, y1, hf(xm, y1) + 0.012)], [(0, 1, 2, 3)], ROAD_YELLOW)

    # ---- 路面
    stub_at = {}
    for (sx0, sy0, sx1, sy1, side, k, kind, c) in plan["stubs"]:
        stub_at[(c, side)] = kind
    river = plan["river"]
    NB = {"E": (1, 0), "W": (-1, 0), "N": (0, 1), "S": (0, -1)}
    n_car = n_st = 0
    tree_spots = []
    for c in sorted(road):
        i, j = c
        a, cc, e, f = cell_rect(i, j)
        h00, h10, h11, h01 = HC(i, j), HC(i + 1, j), HC(i + 1, j + 1), HC(i, j + 1)
        def hf(x, y, a=a, cc=cc, h00=h00, h10=h10, h11=h11, h01=h01):
            u, v = (x - a) / UG, (y - cc) / UG
            return h00 * (1 - u) * (1 - v) + h10 * u * (1 - v) + h11 * u * v + h01 * (1 - u) * v
        opn = set()
        for sd, (dx, dy) in NB.items():
            if (i + dx, j + dy) in road or stub_at.get((c, sd)) in ("road", "open") or (c in river and river[c][0] == (dx, dy)):
                opn.add(sd)
        edges = set("EWNS") - opn
        corners = set()
        for (cn, s1, s2, dx, dy) in (("SW", "S", "W", -1, -1), ("SE", "S", "E", 1, -1), ("NW", "N", "W", -1, 1), ("NE", "N", "E", 1, 1)):
            if s1 in opn and s2 in opn and (i + dx, j + dy) not in road:
                corners.add(cn)
        line = "x" if opn == {"E", "W"} else ("y" if opn == {"N", "S"} else None)
        road_rect(a, cc, e, f, hf, edges, corners, line)
        if line and random.random() < 0.38:                      # 路上的车
            o = random.choice((-0.36, 0.36)); t = random.uniform(0.3, 1.7)
            x, y = (a + t, (cc + f) / 2 + o) if line == "x" else ((a + e) / 2 + o, cc + t)
            car(b, x, y, hf(x, y) + 0.01, 0.0 if line == "x" else math.pi / 2, random)
            n_car += 1
        for sd in edges:                                         # 行道树的位置：路边的空地上（不挨着街区、不在地块里）
            dx, dy = NB[sd]
            n = (i + dx, j + dy)
            if stub_at.get((c, sd)) or not cell_ok(*n) or n in road:
                continue
            if n in used and parcels[used[n]]["kind"] not in ("park",):
                continue
            mx, my = (a + e) / 2 + dx * (UG / 2 + 0.55), (cc + f) / 2 + dy * (UG / 2 + 0.55)
            tree_spots.append((mx + (0 if dx else random.uniform(-0.5, 0.5)), my + (0 if dy else random.uniform(-0.5, 0.5)), random.random(), random.random(), random.uniform(0.82, 1.08)))

    # ---- 路口：接到街区垫板上的一小段；路边到街区之间不到一格的缝铺成人行道
    for (sx0, sy0, sx1, sy1, side, k, kind, c) in plan["stubs"]:
        if kind == "open":
            continue
        i, j = c
        zp = pad_top(k) - 0.004
        if side in "EW":
            xe, xb = (sx0, sx1) if side == "E" else (sx1, sx0)                # 格子的边、街区的边
            hA, hB = (HC(i + 1, j), HC(i + 1, j + 1)) if side == "E" else (HC(i, j), HC(i, j + 1))
            def hf(x, y, xe=xe, xb=xb, hA=hA, hB=hB, y0=sy0, y1=sy1, zp=zp):
                t = (x - xe) / (xb - xe)
                return (hA + (hB - hA) * (y - y0) / (y1 - y0)) * (1 - t) + zp * t
            ed, ln, far = {"S", "N"}, "x", {side}
        else:
            ye, yb = (sy0, sy1) if side == "N" else (sy1, sy0)
            hA, hB = (HC(i, j + 1), HC(i + 1, j + 1)) if side == "N" else (HC(i, j), HC(i + 1, j))
            def hf(x, y, ye=ye, yb=yb, hA=hA, hB=hB, x0=sx0, x1=sx1, zp=zp):
                t = (y - ye) / (yb - ye)
                return (hA + (hB - hA) * (x - x0) / (x1 - x0)) * (1 - t) + zp * t
            ed, ln, far = {"W", "E"}, "y", {side}
        if kind == "road":
            road_rect(sx0, sy0, sx1, sy1, hf, ed, line=ln if max(sx1 - sx0, sy1 - sy0) > 0.0 and min(sx1 - sx0, sy1 - sy0) > 0.5 else None)
        else:
            road_rect(sx0, sy0, sx1, sy1, hf, set(), mat=STONE)
        claim(sx0 - 0.1, sy0 - 0.1, sx1 + 0.1, sy1 + 0.1)
    # ---- 接滨江路：一直铺到滨江路的中线，盖在它上面一点（都是沥青，看不出接缝）
    for c, (d, ends) in river.items():
        i, j = c
        a, cc, e, f = cell_rect(i, j)
        xe = e if d[0] > 0 else a
        hA, hB = (HC(i + 1, j), HC(i + 1, j + 1)) if d[0] > 0 else (HC(i, j), HC(i, j + 1))
        m = 3
        for k in range(m):
            row = []
            for t in (k / m, (k + 1) / m):
                pa = (xe + d[0] * ends[0] * t, cc)
                pb = (xe + d[0] * ends[1] * t, f)
                za = hA if t == 0 else surface(*pa) + 0.05
                zb = hB if t == 0 else surface(*pb) + 0.05
                row.append(((pa[0], pa[1], za), (pb[0], pb[1], zb)))
            (p0, p1), (p2, p3) = row
            b.add([p0, p2, p3, p1] if d[0] > 0 else [p2, p0, p1, p3], [(0, 1, 2, 3)], ASPHALT)
        claim(min(xe, xe + d[0] * max(ends)) - 0.1, cc - 0.1, max(xe, xe + d[0] * max(ends)) + 0.1, f + 0.1)
    # ---- 路的占地：同一行里连着的格子并成一条
    for j in sorted(set(c[1] for c in road)):
        row = sorted(c[0] for c in road if c[1] == j)
        k = 0
        while k < len(row):
            m = k
            while m + 1 < len(row) and row[m + 1] == row[m] + 1:
                m += 1
            claim(X0 + row[k] * UG - 0.15, Y0 + j * UG - 0.15, X0 + (row[m] + 1) * UG + 0.15, Y0 + (j + 1) * UG + 0.15)
            k = m + 1

    # ---- 地块
    def frame(p):
        """地块自己的坐标：u 沿临街的一边，v 从街边往里。返回 (换成世界坐标的函数, 面宽, 进深, u 是否沿世界 x)。"""
        x0, y0, x1, y1, fr = p["x0"], p["y0"], p["x1"], p["y1"], p["front"]
        if fr == "S": f = lambda u, v: (x0 + u, y0 + v)
        elif fr == "N": f = lambda u, v: (x1 - u, y1 - v)
        elif fr == "W": f = lambda u, v: (x0 + v, y1 - u)
        else: f = lambda u, v: (x1 - v, y0 + u)
        ax = fr in "SN"
        return f, ((x1 - x0) if ax else (y1 - y0)), ((y1 - y0) if ax else (x1 - x0)), ax
    def lbox(f, u0, v0, u1, v1, z, h, mat):
        (xa, ya), (xb, yb) = f(u0, v0), f(u1, v1)
        box(b, (xa + xb) / 2, (ya + yb) / 2, z, abs(xb - xa), abs(yb - ya), h, mat)
    def lrise(f, ax, uc, vc, wu, dv, nf, z, rs, pitched=False):
        x, y = f(uc, vc)
        lowrise(b, x, y, wu if ax else dv, dv if ax else wu, nf, z, rs, pitched=pitched)
    def tree(f, u, v, kind, s, z):
        x, y = f(u, v)
        plant(kind, x, y, s, z=z, force=True)
    def pad(p, mat):
        gs = [ground(x, y) for x in (p["x0"], p["cx"], p["x1"]) for y in (p["y0"], p["cy"], p["y1"])]
        zb = min(gs) - 0.4
        box(b, p["cx"], p["cy"], zb, p["x1"] - p["x0"] - 0.06, p["y1"] - p["y0"] - 0.06, max(gs) + 0.05 - zb, mat)
        return max(gs) + 0.05
    def court(f, u0, v0, u1, v1, z, col, col2):
        lbox(f, u0 - 0.08, v0 - 0.08, u1 + 0.08, v1 + 0.08, z, 0.012, ROAD_WHITE)
        lbox(f, u0, v0, u1, v1, z, 0.02, col)
        along_u = (u1 - u0) > (v1 - v0)
        if along_u:
            lbox(f, (u0 + u1) / 2 - 0.03, v0, (u0 + u1) / 2 + 0.03, v1, z, 0.026, ROAD_WHITE)
            for (ua, ub) in ((u0, u0 + (u1 - u0) * 0.2), (u1 - (u1 - u0) * 0.2, u1)):
                lbox(f, ua, (v0 + v1) / 2 - (v1 - v0) * 0.2, ub, (v0 + v1) / 2 + (v1 - v0) * 0.2, z, 0.024, col2)
        else:
            lbox(f, u0, (v0 + v1) / 2 - 0.03, u1, (v0 + v1) / 2 + 0.03, z, 0.026, ROAD_WHITE)
            for (va, vb) in ((v0, v0 + (v1 - v0) * 0.2), (v1 - (v1 - v0) * 0.2, v1)):
                lbox(f, (u0 + u1) / 2 - (u1 - u0) * 0.2, va, (u0 + u1) / 2 + (u1 - u0) * 0.2, vb, z, 0.024, col2)
    COURT_COLS = ((COURT_GREEN, TRACK_RED), (COURT_BLUE, COURT_GREEN), (TRACK_RED, COURT_GREEN))
    n_kind = {}
    for p in parcels:
        kind = p["kind"]
        n_kind[kind] = n_kind.get(kind, 0) + 1
        claim(p["x0"] - 0.05, p["y0"] - 0.05, p["x1"] + 0.05, p["y1"] + 0.05)
        rs = random.Random(int(round(p["cx"] * 173 + p["cy"] * 911)) + 3)
        f, Wd, Dp, ax = frame(p)
        if kind == "school":
            # 学校：一圈红色跑道围着草地的操场，两排教学楼，临街一座门房和两片球场
            zt = pad(p, STONE)
            cu, cv, R, hl = 4.7, Dp - 3.5, 2.7, 1.5
            def stadium(r, n=10):
                pts = [(cu + hl + r * math.cos(-math.pi / 2 + math.pi * k / n), cv + r * math.sin(-math.pi / 2 + math.pi * k / n)) for k in range(n + 1)]
                pts += [(cu - hl + r * math.cos(math.pi / 2 + math.pi * k / n), cv + r * math.sin(math.pi / 2 + math.pi * k / n)) for k in range(n + 1)]
                return [f(u, v) for (u, v) in pts]
            slab(b, stadium(R + 0.07), zt - 0.02, zt + 0.014, ROAD_WHITE)
            slab(b, stadium(R), zt - 0.02, zt + 0.03, TRACK_RED)
            slab(b, stadium(R - 0.7), zt - 0.01, zt + 0.042, LAWN)
            nf = rs.randint(4, 5)
            lrise(f, ax, Wd - 2.5, Dp - 1.6, 3.6, 1.5, nf, zt, rs)
            lrise(f, ax, Wd - 2.5, Dp - 4.5, 3.6, 1.5, nf, zt, rs)
            lrise(f, ax, Wd - 2.2, 1.5, 2.6, 1.3, 3, zt, rs)
            court(f, 1.0, 0.8, 3.7, 2.4, zt, *COURT_COLS[0])
            court(f, 4.5, 0.8, 7.2, 2.4, zt, *COURT_COLS[1])
            x, y = f(Wd - 4.6, 1.2)
            prism(b, x, y, zt, 0.03, 1.9, STEEL, n=6)
            box(b, x + 0.17, y, zt + 1.6, 0.3, 0.02, 0.22, BOAT_RED)
            for k in range(6):
                tree(f, 0.5 + k * (Wd - 5.4) / 5, 0.35, "ginkgo" if k % 2 else "tree", rs.uniform(0.8, 1.0), zt)
            for k in range(4):
                tree(f, Wd - 0.45, 1.0 + k * (Dp - 2.0) / 3, "tree", rs.uniform(0.8, 1.0), zt)
        elif kind == "courts":
            # 球场：四片塑胶球场，后面一排树
            zt = pad(p, CONCRETE)
            uw, vw = (Wd - 1.4) / 2, (Dp - 1.9) / 2
            for a_ in range(2):
                for c_ in range(2):
                    u0, v0 = 0.5 + a_ * (uw + 0.4), 0.5 + c_ * (vw + 0.4)
                    court(f, u0, v0, u0 + uw, v0 + vw, zt, *COURT_COLS[(a_ + 2 * c_ + rs.randrange(3)) % 3])
            for k in range(4):
                tree(f, 0.8 + k * (Wd - 1.6) / 3, Dp - 0.3, "tree" if k % 2 else "ginkgo", rs.uniform(0.75, 0.95), zt)
        elif kind == "parking":
            # 停车场：两组背靠背的车位，后面一条绿化带，门口一间岗亭
            zt = pad(p, ASPHALT)
            for (va, vb) in ((1.0, 1.52), (3.4, 3.92)):
                lbox(f, 0.5, (va + vb) / 2 - 0.02, Wd - 0.5, (va + vb) / 2 + 0.02, zt, 0.012, ROAD_WHITE)
                for vv in (va, vb):
                    u = 0.7
                    while u < Wd - 0.7:
                        if rs.random() < 0.68:
                            x, y = f(u, vv)
                            car(b, x, y, zt + 0.01, math.pi / 2 if ax else 0.0, rs)
                        u += 0.3
            lbox(f, 0.3, Dp - 0.95, Wd - 0.3, Dp - 0.3, zt, 0.04, LAWN)
            for k in range(3):
                tree(f, 0.9 + k * (Wd - 1.8) / 2, Dp - 0.62, "tree", rs.uniform(0.8, 1.0), zt + 0.03)
            lbox(f, 0.3, 0.25, 0.9, 0.7, zt, 0.4, WHITE_WALL)
            lbox(f, 0.24, 0.19, 0.96, 0.76, zt + 0.4, 0.05, FERRY_BLUE)
        elif kind == "plaza":
            # 广场：中间一座喷水池，四角四块带树的草地
            zt = pad(p, STONE)
            lbox(f, 0.7, 0.7, Wd - 0.7, Dp - 0.7, zt, 0.02, GRANITE)
            x, y = f(Wd / 2, Dp / 2)
            prism(b, x, y, zt, 1.3, 0.14, MARBLE, n=18)
            prism(b, x, y, zt, 1.08, 0.165, POND, n=18)
            prism(b, x, y, zt, 0.3, 0.3, MARBLE, n=10)
            cone(b, x, y, zt + 0.3, 0.1, 0.03, 0.5, MARBLE, n=8, uv=False)
            for (ua, va) in ((1.0, 1.0), (Wd - 3.0, 1.0), (1.0, Dp - 3.0), (Wd - 3.0, Dp - 3.0)):
                lbox(f, ua, va, ua + 2.0, va + 2.0, zt, 0.05, LAWN)
                for (du, dv) in ((0.55, 0.55), (1.45, 1.45), (0.55, 1.45), (1.45, 0.55)):
                    if rs.random() < 0.75:
                        tree(f, ua + du, va + dv, rs.choice(("ginkgo", "tree", "maple")), rs.uniform(0.75, 1.0), zt + 0.04)
        elif kind == "shops":
            # 沿街商铺：一排两三层的小楼，后院几棵树
            zt = pad(p, STONE)
            u = 0.35
            while True:
                w, d = rs.uniform(2.2, 3.3), rs.uniform(1.6, 2.0)
                if u + w > Wd - 0.3:
                    break
                lrise(f, ax, u + w / 2, 0.45 + d / 2, w, d, rs.choice((2, 2, 3)), zt, rs, pitched=rs.random() < 0.6)
                u += w + rs.uniform(0.25, 0.5)
            for k in range(int(Wd / 2.4)):
                tree(f, 1.0 + k * 2.4 + rs.uniform(-0.3, 0.3), Dp - 0.6, rs.choice(("tree", "tree", "ginkgo")), rs.uniform(0.75, 1.0), zt)
        elif kind == "nursery":
            # 苗圃：一垄一垄的地，垄上是成行的小树；角上一间棚屋
            zt = pad(p, SOIL)
            nrow = int((Dp - 1.0) / 1.0)
            for k in range(nrow):
                v = 0.8 + k * (Dp - 1.6) / max(1, nrow - 1)
                lbox(f, 0.4, v - 0.24, Wd - 2.2 if k < 2 else Wd - 0.4, v + 0.24, zt, 0.03, LAWN)
                kd = ("ginkgo", "tree", "maple", "pine", "tree")[k % 5]
                u = 0.8
                while u < (Wd - 2.6 if k < 2 else Wd - 0.7):
                    tree(f, u, v, kd, rs.uniform(0.5, 0.68), zt + 0.02)
                    u += 0.95
            lbox(f, Wd - 1.9, 0.4, Wd - 0.4, 1.5, zt, 0.42, CONCRETE)
            lbox(f, Wd - 1.96, 0.34, Wd - 0.34, 1.56, zt + 0.42, 0.05, FLATROOF)
        else:
            # 公园：不垫板，就在草地上。一口池塘，绕池一圈石径，一条小路通到街边，四周成片的树；大一点的再加一座亭子
            pu, pv = Wd * rs.uniform(0.42, 0.58), Dp * rs.uniform(0.45, 0.6)
            R = min(Wd, Dp) * rs.uniform(0.16, 0.2)
            cx, cy = f(pu, pv)
            z = max(ground(cx + R * math.cos(k * math.pi / 4), cy + R * math.sin(k * math.pi / 4)) for k in range(8))
            n = 20
            wob = [1.0 + 0.16 * math.sin(3 * (2 * math.pi * k / n) + rs.uniform(0, 6.28) * 0 + p["cx"]) + 0.1 * math.sin(2 * (2 * math.pi * k / n) + p["cy"]) for k in range(n)]
            ring = lambda r, zz: [(cx + r * wob[k] * math.cos(2 * math.pi * k / n), cy + r * wob[k] * math.sin(2 * math.pi * k / n), zz) for k in range(n)]
            ri, top = R - 0.26, z + 0.1
            v_ = ring(R, z - 0.45) + ring(R, top) + ring(ri, top) + ring(ri, z - 0.05)
            f_ = []
            for k in range(n):
                k2 = (k + 1) % n
                f_ += [(k, k2, n + k2, n + k), (n + k, n + k2, 2 * n + k2, 2 * n + k), (2 * n + k, 2 * n + k2, 3 * n + k2, 3 * n + k)]
            b.add(v_, f_, GRANITE)
            b.add(ring(ri, z + 0.04), [tuple(range(n))], POND)
            loop = [(cx + (R + 1.0) * 1.12 * math.cos(2 * math.pi * k / 14), cy + (R + 1.0) * 1.12 * math.sin(2 * math.pi * k / 14)) for k in range(15)]
            path(b, loop, w=0.42)
            gx, gy = f(pu, 0.2)
            k0 = min(range(14), key=lambda k: math.hypot(loop[k][0] - gx, loop[k][1] - gy))
            path(b, [(gx, gy), loop[k0]], w=0.42)
            pav = None
            if Wd * Dp > 90:
                pav = f(pu + (R + 2.4) * (1 if pu < Wd / 2 else -1), pv + rs.uniform(-0.6, 0.6))
                pavilion_jn(b, pav[0], pav[1], 0.5, 0.62, n=6, roof=rs.choice((DARK_TILE, GOLD)))
            m = int(Wd * Dp * 0.3)
            for k in range(m):
                u, v = rs.uniform(0.5, Wd - 0.5), rs.uniform(0.5, Dp - 0.5)
                x, y = f(u, v)
                dd = math.hypot(x - cx, y - cy)
                k1, s1 = rs.random(), rs.uniform(1.05, 1.6)
                if dd < R * 1.2 + 0.5 or abs(dd - (R + 1.0) * 1.12) < 0.6 or (pav and math.hypot(x - pav[0], y - pav[1]) < 1.5) \
                        or (abs(u - pu) < 0.6 and v < pv):
                    continue
                if dd < R + 3.0:
                    kd = "willow" if k1 < 0.5 else ("maple" if k1 < 0.75 else "tree")
                else:
                    kd = "tree" if k1 < 0.4 else ("ginkgo" if k1 < 0.6 else ("maple" if k1 < 0.75 else ("pine" if k1 < 0.9 else "bush")))
                plant(kd, x, y, s1, force=True)

    # ---- 行道树
    for (x, y, k1, k2, s1) in tree_spots:
        if k1 < 0.85:
            plant("ginkgo" if k2 < 0.45 else "tree", x, y, s1, force=True)
            n_st += 1
    # ---- 剩下的空地：成片的树丛（一丛几棵，丛与丛之间留出草地），江边多垂柳
    NX, NY = plan["NX"], plan["NY"]
    left = [(i, j) for i in range(NX) for j in range(NY) if cell_ok(i, j) and (i, j) not in road and (i, j) not in used]
    left_set = set(left)
    random.shuffle(left)
    groves = []
    for (i, j) in left:
        if len(groves) >= 110:
            break
        gx, gy = X0 + (i + random.random()) * UG, Y0 + (j + random.random()) * UG
        if any(math.hypot(gx - qx, gy - qy) < 6.5 for (qx, qy) in groves):
            continue
        groves.append((gx, gy))
        near = lake_depth(gx, gy) > -15.0
        for k in range(random.randint(4, 8)):
            x, y = gx + random.gauss(0, 1.5), gy + random.gauss(0, 1.5)
            k1, s1 = random.random(), random.uniform(1.1, 1.65)
            if (int((x - X0) // UG), int((y - Y0) // UG)) not in left_set:
                continue
            if near:
                kd = "willow" if k1 < 0.45 else ("tree" if k1 < 0.75 else ("ginkgo" if k1 < 0.9 else "maple"))
            else:
                kd = "tree" if k1 < 0.4 else ("ginkgo" if k1 < 0.58 else ("maple" if k1 < 0.72 else ("pine" if k1 < 0.92 else "bush")))
            plant(kd, x, y, s1, force=True)
    del KEEP[n0:]
    b.build()
    print(f"[yc] urban: road cells {len(road)}, stubs {len(plan['stubs'])}, river links {len(river)}, cars {n_car}, street trees {n_st}, "
          f"parcels {n_kind}, groves {len(groves)}, new plants {N_PLANTS - np0}")
    random.setstate(st)

# ----------------------------------------------------------------------------- 石矶的岩壁：一块一块垒起来的层状岩
CRAG_Q = {}      # crag() 留给 tower_hill() 的查询：把岩壁上的灌木、小松推到岩块的表面上
def crag():
    """石矶四周的岩壁。
    原来岩壁就是地形网格本身：高度场在陡坡上一格宽、两三格高，贴图被拉成竖条，
    加上按距离起伏的那一点错落，放大了看是一张编织物一样的格子，没有一块像石头的面。
    高度场做不了近乎直立的岩面，所以这里另外包一层岩块：
      - 岩层：一层层略微倾斜的层面，厚的两个多单位，薄的三四十厘米（沙盘尺度），厚薄混着来；
      - 节理：几条贯通上下的主节理把岩壁分成段，每层里再按层厚切成块，节理略斜，上下层错缝；
      - 岩块：每块是一个独立的小棱柱，正面直立或略后仰，各自凸出的深浅不同，棱角削掉一圈，有的缺一个角；
        块顶是台阶一样的小平台，上一层比下一层收进去一点。
    岩块一律贴在地形网格的外面（按网格真正的表面量，不按地形函数：两者在崖脚能差出半格），
    四周和顶底往里收到地形里面，所以块与块之间、块与山体之间没有缝。原来的地形网格不动。
    崖脚再撒一圈大小不一的落石。全部用自己的随机数。"""
    t0 = time.time()
    R = random.Random(4107)
    X0, X1, Y0, Y1 = HILL_BOX
    LIP = TIER_A - 2.6                                            # 岩壁顶：挡墙脚下那一圈平台的高度
    RC = 3.0                                                      # 四个拐角在展开长度里各占四分之一圆（名义半径）
    QA = math.pi / 2 * RC
    SEG = (X1 - X0, QA, Y1 - Y0, QA, X1 - X0, QA, Y1 - Y0, QA)    # 南、东南角、东、东北角、北、西北角、西、西南角
    S0 = [sum(SEG[:k]) for k in range(8)]
    PER = sum(SEG)
    CORNER = {1: (X1, Y0, -math.pi / 2), 3: (X1, Y1, 0.0), 5: (X0, Y1, math.pi / 2), 7: (X0, Y0, math.pi)}
    def contour(s, d):
        """沿挡墙外皮逆时针走了 s、再往外 d 的点。"""
        s %= PER
        k = 0
        while k < 7 and s > SEG[k]:
            s -= SEG[k]; k += 1
        if k == 0:
            return X0 + s, Y0 - d
        if k == 2:
            return X1 + d, Y0 + s
        if k == 4:
            return X1 - s, Y1 + d
        if k == 6:
            return X0 - d, Y1 - s
        cx, cy, a0 = CORNER[k]
        a = a0 + s / QA * math.pi / 2
        return cx + d * math.cos(a), cy + d * math.sin(a)
    def locate(x, y):
        """contour 的反函数：(s, d)。"""
        if X0 <= x <= X1 and y <= Y0:
            return x - X0, Y0 - y
        if x >= X1 and Y0 <= y <= Y1:
            return S0[2] + y - Y0, x - X1
        if X0 <= x <= X1 and y >= Y1:
            return S0[4] + X1 - x, y - Y1
        if x <= X0 and Y0 <= y <= Y1:
            return S0[6] + Y1 - y, X0 - x
        k = 1 if (x > X1 and y < Y0) else (3 if (x > X1) else (5 if y > Y1 else 7))
        cx, cy, a0 = CORNER[k]
        fr = ((math.atan2(y - cy, x - cx) - a0) % (2 * math.pi)) / (math.pi / 2)
        return S0[k] + min(1.0, fr) * QA, math.hypot(x - cx, y - cy)
    # ---- 地形网格真正的表面（和 island() 同一套格点）
    gx0, gy0 = ISL[0], ISL[1]
    nxg, nyg = int(math.ceil((ISL[2] - ISL[0]) / GSTEP)) + 1, int(math.ceil((ISL[3] - ISL[1]) / GSTEP)) + 1
    sxg, syg = (ISL[2] - ISL[0]) / (nxg - 1), (ISL[3] - ISL[1]) / (nyg - 1)
    node = {}
    def nz(i, j):
        q = node.get((i, j))
        if q is None:
            q = node[(i, j)] = terrain_geo(gx0 + i * sxg, gy0 + j * syg)[0]
        return q
    def mesh_top(x, y):
        fx, fy = (x - gx0) / sxg, (y - gy0) / syg
        i, j = int(math.floor(fx)), int(math.floor(fy))
        u, v = fx - i, fy - j
        a, bq, c, d = nz(i, j), nz(i + 1, j), nz(i + 1, j + 1), nz(i, j + 1)
        # 一个四边形沿哪条对角线剖成两个三角形说不准：两种剖法里取高的
        z1 = (a + (bq - a) * u + (c - bq) * v) if u >= v else (a + (c - d) * u + (d - a) * v)
        z2 = (a + (bq - a) * u + (d - a) * v) if u + v <= 1.0 else (c + (d - c) * (1 - u) + (bq - c) * (1 - v))
        return max(z1, z2)
    # ---- 每隔 DS 量一条剖面：岩壁在各个高度离挡墙多远（DT）、崖脚多高（FOOT）、块底埋到多深（FOOTC）
    NS = int(round(PER / 0.25)); DS = PER / NS
    ZB, DZ = -1.2, 0.2
    NZ = int((LIP + 1.2 - ZB) / DZ) + 2
    DT, FOOT, FOOTC, OK = [], [], [], []
    for i in range(NS):
        s = i * DS
        prof = []
        d = 0.3
        while d <= 7.6:
            prof.append((d, mesh_top(*contour(s, d)))); d += 0.05
        started, kf = False, None
        for k in range(3, len(prof) - 3):
            sl = (prof[k - 3][1] - prof[k + 3][1]) / 0.3
            if not started:
                started = sl > 2.0
            elif sl < 0.9:
                kf = k; break
        if not started:
            DT.append([1.0] * NZ); FOOT.append(LIP); FOOTC.append(LIP); OK.append(False)
            continue
        if kf is None:
            kf = len(prof) - 1
        dfoot, zfoot = prof[kf]
        row, last = [], dfoot
        for j in range(NZ):
            zt = ZB + j * DZ
            if zt <= zfoot:
                q = dfoot + 0.25 * (zfoot - zt)
            else:
                q = max((dd for dd, zz in prof[:kf + 1] if zz >= zt), default=None)
                if q is None:
                    q = last                                      # 岩壁顶以上：沿用最上面一档
            row.append(q); last = q
        DT.append(row); FOOT.append(zfoot)
        FOOTC.append(max(-1.1, min(zz for dd, zz in prof[kf:] if dd <= dfoot + 1.8) - 0.3))
        OK.append(abs(prof[4][1] - LIP) < 0.25 and LIP - zfoot > 0.9)
    def _it(s):
        fs = (s % PER) / DS
        i = int(fs)
        return i % NS, (i + 1) % NS, fs - i
    def Db(s, z):
        i, i2, u = _it(s)
        fz = min(max((z - ZB) / DZ, 0.0), NZ - 1.001)
        j = int(fz); v = fz - j
        return (DT[i][j] * (1 - v) + DT[i][j + 1] * v) * (1 - u) + (DT[i2][j] * (1 - v) + DT[i2][j + 1] * v) * u
    def footc(s):
        i, i2, u = _it(s)
        return min(FOOTC[i], FOOTC[i2])
    def ok(s):
        i, i2, u = _it(s)
        return OK[i] and OK[i2]
    def dip(s):
        """层面的高低：岩层往东、往北抬起来，再带一点起伏。"""
        x, y = contour(s, 2.0)
        return 0.10 * (x - 12.0) + 0.06 * (y + 6.0) + 0.12 * math.sin(0.33 * s + 1.3)
    def rise(s):
        return -0.08 + 0.4 * vnoise(s * 0.9 + 5.0, 2.5) ** 1.5    # 岩壁顶参差不齐，有的地方高出平台一截
    def large(s, z):
        return 0.8 * smooth01((fbm(s * 0.17 + 3.1, z * 0.06 + 1.7, 3) - 0.32) / 0.36)   # 大的凸凹：扶壁和凹槽
    def cl(z, lc, fc):
        if z > lc - 0.35:
            z = lc                                                # 离顶不到一小截的并到顶上，不留薄片
        return max(z, fc)
    V, F, C, BL = [], [], [], []
    stat = [0, 0]
    def block(sLb, sLt, sRb, sRt, w0, w1, tone, warm, gl):
        r1, r2, r3, r4, r5, r6, r7 = (R.random() for _ in range(7))
        tw = [R.uniform(-0.07, 0.07) for _ in range(4)]
        T = w1 - w0
        wid = (sRb + sRt - sLb - sLt) / 2
        sc = (sLb + sLt + sRb + sRt) / 4
        if wid < 0.12 or not ok(sc):
            return
        hs = []
        for a in (0.0, 0.5, 1.0):
            s = (sLb + sLt) / 2 + ((sRb + sRt) / 2 - (sLb + sLt) / 2) * a
            dp, lc, fc = dip(s), LIP + rise(s), footc(s)
            hs.append(cl(w1 + dp, lc, fc) - cl(w0 + dp, lc, fc))
        if max(hs) < 0.08:
            return
        off0 = 0.14 + 0.52 * r1 ** 1.5 + (0.30 if r2 < 0.07 else 0.0) - gl
        if r2 > 0.93:
            off0 = 0.06                                           # 掉了一块留下的凹龛
        off0 = max(0.05, off0)
        kv = 0.5 + 0.5 * r3                                       # 正面有多直立（1 = 直上直下，0 = 顺着山坡）
        ch = min(0.16, 0.2 * min(wid, T)) * (0.5 + 0.9 * r4)      # 削棱的宽度
        corner = int(r5 / 0.1) if r5 < 0.4 else -1                # 缺角
        chip = 0.12 + 0.25 * r6
        CA, CB = ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))[max(0, corner)]
        LG = [large(sLb, w0 + dip(sLb)) + tw[0], large(sRb, w0 + dip(sRb)) + tw[1],
              large(sRt, w1 + dip(sRt)) + tw[2], large(sLt, w1 + dip(sLt)) + tw[3]]
        if WEB:
            A = [0.0, 0.5, 1.0] if wid > 1.7 else [0.0, 1.0]
            Bv = [0.0, 0.5, 1.0] if T > 1.7 else [0.0, 1.0]
        else:
            ca, cb = ch / wid, ch / T
            na, nb = max(1, int((wid - 2 * ch) / 0.33)), max(1, int((T - 2 * ch) / 0.33))
            A = [0.0] + [ca + (1 - 2 * ca) * i / na for i in range(na + 1)] + [1.0]
            Bv = [0.0] + [cb + (1 - 2 * cb) * i / nb for i in range(nb + 1)] + [1.0]
        k = tone * (0.86 + 0.26 * r7) * (0.92 + 0.3 * (off0 - 0.14)) * (1.0 - 0.5 * min(1.0, gl / 0.5))
        col = (k * (1.0 + 0.05 * warm), k, k * (1.0 - 0.10 * warm))
        def pt(a, bb, edge):
            sl, sr = sLb + (sLt - sLb) * bb, sRb + (sRt - sRb) * bb
            s = sl + (sr - sl) * a
            dp, lc, fc = dip(s), LIP + rise(s), footc(s)
            zlo, zhi = cl(w0 + dp, lc, fc), cl(w1 + dp, lc, fc)
            z = zlo + (zhi - zlo) * bb
            base = Db(s, z)
            d = (1 - kv) * base + kv * Db(s, zlo) + off0 + (LG[0] * (1 - a) + LG[1] * a) * (1 - bb) + (LG[3] * (1 - a) + LG[2] * a) * bb
            d += 0.07 * (fbm(s * 2.1 + 9.0, z * 2.1, 2) - 0.5)
            if edge and not WEB:
                d -= ch * (0.55 + 0.6 * vnoise(s * 7.3, z * 7.3))
            if corner >= 0:
                d -= chip * max(0.0, 1.0 - math.hypot((a - CA) * wid, (bb - CB) * T) / (0.5 * min(wid, T)))
            d = max(d, base + 0.04)
            deep = 0.12 if z >= lc - 1e-6 else base - 0.35        # 顶上一排一直收到挡墙脚下
            return s, z, d, min(deep, d - 0.2)
        na, nb = len(A), len(Bv)
        v0 = len(V)
        info = {}
        for j, bb in enumerate(Bv):
            for i, a in enumerate(A):
                edge = i in (0, na - 1) or j in (0, nb - 1)
                s, z, d, deep = pt(a, bb, edge)
                x, y = contour(s, d)
                V.append((x, y, z))
                C.append(tuple(c * (0.72 if (edge and not WEB) else 1.0) for c in col))
                if edge:
                    info[(i, j)] = (s, z, deep)
        for j in range(nb - 1):
            for i in range(na - 1):
                a_ = v0 + j * na + i
                F.append((a_, a_ + 1, a_ + na + 1, a_ + na))
        # 四周和顶底往里收：沿边界逆时针走一圈，每个点配一个埋在山体里的点
        loop = [(i, 0) for i in range(na)] + [(na - 1, j) for j in range(1, nb)] \
             + [(i, nb - 1) for i in range(na - 2, -1, -1)] + [(0, j) for j in range(nb - 2, 0, -1)]
        d0 = len(V)
        for (i, j) in loop:
            s, z, deep = info[(i, j)]
            x, y = contour(s, deep)
            V.append((x, y, z)); C.append(tuple(c * 0.45 for c in col))
        n = len(loop)
        for q in range(n):
            (i, j), (i2, j2) = loop[q], loop[(q + 1) % n]
            F.append((v0 + j * na + i, d0 + q, d0 + (q + 1) % n, v0 + j2 * na + i2))
        BL.append((sLb, sLt, sRb, sRt, w0, w1, off0 + sum(LG) / 4, kv))
        stat[0] += 1
    # ---- 岩层（自下而上）：厚、中、薄混着来，不连着出两层厚的；少数几层是发暗发红的铁质层
    beds, w, big = [], -4.4, False
    while w < LIP + 3.6:
        r = R.random()
        if r < 0.22 and not big:
            t, big = R.uniform(1.5, 2.5), True
        elif r < 0.60:
            t, big = R.uniform(0.7, 1.3), False
        else:
            t, big = R.uniform(0.35, 0.7), False
        tone, warm = R.uniform(0.84, 1.12), R.random()
        if R.random() < 0.16:
            tone, warm = tone * 0.72, 1.3
        beds.append((w, w + t, tone, warm)); w += t
    # ---- 岩壁露出来的两段：东南角到蛇山接上来的地方；东北角经北面、西面到南面台地的西端。
    # 东面是蛇山的坡，南面中段是石砌的台地，都没有岩壁
    SPANS = ((S0[0] + TIER_X[1] - X0 + 0.1, 50.5), (62.5, PER + TIER_X[0] - X0 - 0.1))
    for (sa, sb) in SPANS:
        ms = [sa]
        while sb - ms[-1] > 6.5:
            ms.append(ms[-1] + R.uniform(2.4, 6.0))
        ms.append(sb)
        ml = [0.0] + [R.uniform(-0.10, 0.10) for _ in ms[1:-1]] + [0.0]                       # 主节理略斜
        mg = [0.0] + [(R.uniform(0.2, 0.5) if R.random() < 0.45 else 0.0) for _ in ms[1:-1]] + [0.0]   # 有的主节理是一道凹槽
        for m in range(len(ms) - 1):
            # 每一段里层面略有出入：有的相邻两层并成一层，层面上下错动一点。
            # 不这样的话每条层面都从头贯到尾，岩壁是一摞整齐的横条
            bm, q = [], 0
            while q < len(beds):
                w0, w1, tone, warm = beds[q]
                if q + 1 < len(beds) and R.random() < 0.3 and beds[q + 1][1] - w0 < 2.9:
                    w1 = beds[q + 1][1]; q += 1
                bm.append([w0, w1, tone * R.uniform(0.94, 1.06), warm]); q += 1
            for q in range(len(bm) - 1):
                lim = 0.25 * min(bm[q][1] - bm[q][0], bm[q + 1][1] - bm[q + 1][0])
                j = max(-lim, min(lim, R.uniform(-0.16, 0.16)))
                bm[q][1] += j; bm[q + 1][0] += j
            for (w0, w1, tone, warm) in bm:
                T = w1 - w0
                Lb, Lt = ms[m] + ml[m] * (w0 - 5.0), ms[m] + ml[m] * (w1 - 5.0)
                Rb, Rt = ms[m + 1] + ml[m + 1] * (w0 - 5.0), ms[m + 1] + ml[m + 1] * (w1 - 5.0)
                Wm = (Rb + Rt - Lb - Lt) / 2
                n = max(1, int(round(Wm / min(3.8, max(0.55, T * R.uniform(0.9, 2.6))))))
                cuts = [0.0] + [(i + R.uniform(-0.3, 0.3)) / n for i in range(1, n)] + [1.0]
                lim = 0.28 * Wm / n
                sh = [0.0] + [max(-lim, min(lim, R.uniform(-0.18, 0.18) * T / 2)) for _ in range(1, n)] + [0.0]
                for i in range(n):
                    eLb, eLt = Lb + (Rb - Lb) * cuts[i] - sh[i], Lt + (Rt - Lt) * cuts[i] + sh[i]
                    eRb, eRt = Lb + (Rb - Lb) * cuts[i + 1] - sh[i + 1], Lt + (Rt - Lt) * cuts[i + 1] + sh[i + 1]
                    mid = (eLb + eLt + eRb + eRt) / 4
                    gl = mg[m] * math.exp(-((mid - (Lb + Lt) / 2) / 0.7) ** 2) + mg[m + 1] * math.exp(-(((Rb + Rt) / 2 - mid) / 0.7) ** 2)
                    rs, ra, rb = R.random(), R.uniform(0.3, 0.45), R.uniform(0.55, 0.7)
                    fr = [0.0, 1.0]
                    if T > 0.9 and rs < 0.18:                     # 一块里再裂成两三片
                        fr = [0.0, (ra + rb) / 2, 1.0] if rs < 0.11 else [0.0, ra, rb, 1.0]
                    for q in range(len(fr) - 1):
                        f0, f1 = fr[q], fr[q + 1]
                        block(eLb + (eLt - eLb) * f0, eLb + (eLt - eLb) * f1, eRb + (eRt - eRb) * f0, eRb + (eRt - eRb) * f1,
                              w0 + T * f0, w0 + T * f1, tone, warm, gl)
    # ---- 崖脚的落石：压扁的圆角方块，随机削几刀
    def boulder(cx, cy, cz, rr, seed):
        Rb_ = random.Random(seed)
        n = 1 if WEB else 3
        rad = (rr * Rb_.uniform(0.85, 1.3), rr * Rb_.uniform(0.65, 1.0), rr * Rb_.uniform(0.45, 0.8))
        ang, tilt = Rb_.uniform(0, math.pi), Rb_.uniform(-0.25, 0.25)
        cuts = []
        for _ in range(3):
            u = mathutils.Vector((Rb_.uniform(-1, 1), Rb_.uniform(-1, 1), Rb_.uniform(-0.2, 1))).normalized()
            cuts.append((u, Rb_.uniform(0.5, 0.82)))
        k = Rb_.uniform(0.78, 1.1)
        warm = Rb_.random()
        col = (k * (1.0 + 0.05 * warm), k, k * (1.0 - 0.10 * warm))
        rot = mathutils.Euler((tilt, 0.0, ang)).to_matrix()
        idx = {}
        def vid(i, j, kk):
            q = idx.get((i, j, kk))
            if q is None:
                p = mathutils.Vector((2.0 * i / n - 1.0, 2.0 * j / n - 1.0, 2.0 * kk / n - 1.0))
                p /= (abs(p.x) ** 3.5 + abs(p.y) ** 3.5 + abs(p.z) ** 3.5) ** (1 / 3.5)
                for (u, h) in cuts:
                    e = p.dot(u) - h
                    if e > 0:
                        p -= u * e
                p *= 1.0 + Rb_.uniform(-0.06, 0.06)
                p = rot @ mathutils.Vector((p.x * rad[0], p.y * rad[1], p.z * rad[2]))
                q = idx[(i, j, kk)] = len(V)
                V.append((cx + p.x, cy + p.y, cz + p.z)); C.append(col)
            return q
        for a_ in range(n):
            for b_ in range(n):
                F.append((vid(n, a_, b_), vid(n, a_ + 1, b_), vid(n, a_ + 1, b_ + 1), vid(n, a_, b_ + 1)))
                F.append((vid(0, a_, b_), vid(0, a_, b_ + 1), vid(0, a_ + 1, b_ + 1), vid(0, a_ + 1, b_)))
                F.append((vid(a_, n, b_), vid(a_, n, b_ + 1), vid(a_ + 1, n, b_ + 1), vid(a_ + 1, n, b_)))
                F.append((vid(a_, 0, b_), vid(a_ + 1, 0, b_), vid(a_ + 1, 0, b_ + 1), vid(a_, 0, b_ + 1)))
                F.append((vid(a_, b_, n), vid(a_ + 1, b_, n), vid(a_ + 1, b_ + 1, n), vid(a_, b_ + 1, n)))
                F.append((vid(a_, b_, 0), vid(a_, b_ + 1, 0), vid(a_ + 1, b_ + 1, 0), vid(a_ + 1, b_, 0)))
        stat[1] += 1
    for (sa, sb) in SPANS:
        s = sa + 0.3
        while s < sb - 0.6:
            s += R.uniform(0.25, 1.5)
            rr = 0.15 + 0.5 * R.random() ** 2.4                   # 多数是小石头，偶尔一块大的
            far = R.uniform(0.5, 1.8) if R.random() < 0.3 else 0.0
            dd = R.uniform(0.2, 0.8) + 0.5 * rr + far
            seed = R.randrange(1 << 30)
            if not ok(s):
                continue
            i, i2, u = _it(s)
            x, y = contour(s, Db(s, FOOT[i] + 0.2) + 0.55 + dd)
            z = mesh_top(x, y)
            so, off = bridge_so(x, y)
            if z < -0.4 or (abs(off) < 2.6 and -52.0 < so < 12.0) or (TIER_X[0] - 0.3 < x < TIER_X[1] + 0.3 and y < Y0):
                continue
            boulder(x, y, z + 0.12 * rr, rr, seed)
    b = B("Crag")
    b.add(V, F, CRAG)
    ob = b.build()
    if WEB:
        # 网页导出时存成向量：存成颜色属性的话，glTF 导出器会把它当成顶点色导出去，而不是 _vcol 烘好的那一份（岩壁成了一片白）
        at = ob.data.attributes.new("rockc", 'FLOAT_VECTOR', 'POINT')
        at.data.foreach_set("vector", [c for col in C for c in col])
    else:
        at = ob.data.attributes.new("rockc", 'FLOAT_COLOR', 'POINT')
        at.data.foreach_set("color", [c for col in C for c in (col[0], col[1], col[2], 1.0)])
    def push(x, y, z):
        """岩壁上的一点（原地形表面）→ 盖在它外面的那块岩石的正面。"""
        s, d = locate(x, y)
        for s_ in (s, s + PER):
            w = z - dip(s_)
            for (sLb, sLt, sRb, sRt, w0, w1, off, kv) in BL:
                if w0 <= w < w1:
                    bb = (w - w0) / (w1 - w0)
                    if sLb + (sLt - sLb) * bb <= s_ < sRb + (sRt - sRb) * bb:
                        zlo = cl(w0 + dip(s_), LIP + rise(s_), footc(s_))
                        return contour(s_, (1 - kv) * Db(s_, z) + kv * Db(s_, zlo) + off - 0.08)
        return x, y
    CRAG_Q["push"] = push
    print(f"[yc] crag: blocks={stat[0]} boulders={stat[1]} verts={len(V)} faces={len(F)} in {time.time() - t0:.1f}s")

def tower_hill(b):
    """黄鹤楼脚下的砌体：山顶广场四周的挡墙和栏杆，南面三层石砌台地和之字形台阶，牌坊、碑廊、四角的亭子，前场铺地，再补树。
    山体本身（岩壁、削坡）在 terrain_geo() 里。"""
    X0, X1, Y0, Y1 = HILL_BOX
    cx = TOWER[0]
    XA, XB = TIER_X
    YB, YC = TIER_Y
    # ---- 山顶广场的挡墙：墙脚埋在岩石里，露出约 2.6 高；四面对接，不在拐角重叠
    wt, zb = 0.8, TIER_A - 4.6
    hh = TIER_A - 0.03 - zb
    box(b, (X0 + X1) / 2, Y0 + wt / 2, zb, X1 - X0, wt, hh, STONE)
    box(b, (X0 + X1) / 2, Y1 - wt / 2, zb, X1 - X0, wt, hh, STONE)
    box(b, X0 + wt / 2, (Y0 + Y1) / 2, zb, wt, Y1 - Y0 - 2 * wt, hh, STONE)
    box(b, X1 - wt / 2, (Y0 + Y1) / 2, zb, wt, Y1 - Y0 - 2 * wt, hh, STONE)
    zr = TIER_A - 0.03
    rail(b, [(X0 + 0.2, Y0 + 0.2), (2.0, Y0 + 0.2)], zr, step=0.7, closed=False, mat=WHITE_WALL, post=0.4)
    rail(b, [(3.5, Y0 + 0.2), (20.5, Y0 + 0.2)], zr, step=0.7, closed=False, mat=WHITE_WALL, post=0.4)
    rail(b, [(22.0, Y0 + 0.2), (X1 - 0.2, Y0 + 0.2), (X1 - 0.2, Y1 - 0.2), (X0 + 0.2, Y1 - 0.2), (X0 + 0.2, Y0 + 0.2)], zr,
         step=0.7, closed=False, mat=WHITE_WALL, post=0.4)
    # ---- 南面两层台地（实心砌体）
    box(b, (XA + XB) / 2, (Y0 + YB) / 2, -0.2, XB - XA, Y0 - YB, TIER_B + 0.2, STONE)
    box(b, (XA + XB) / 2, (YB + YC) / 2, -0.2, XB - XA, YB - YC, TIER_C + 0.2, STONE)
    for (ye, zt, yn) in ((YB, TIER_B, Y0), (YC, TIER_C, YB)):
        rail(b, [(XA + 0.15, yn - 0.1), (XA + 0.15, ye + 0.15), (cx - 1.6, ye + 0.15)], zt, step=0.7, closed=False, mat=WHITE_WALL, post=0.4)
        rail(b, [(cx + 1.6, ye + 0.15), (XB - 0.15, ye + 0.15), (XB - 0.15, yn - 0.1)], zt, step=0.7, closed=False, mat=WHITE_WALL, post=0.4)
    # ---- 之字形台阶：每层贴着挡墙走，实心踏步，外侧带栏杆
    def flight(xh, xf, yc, z_top, z_bot, base, n=14, w=1.5):
        run, rise = (xf - xh) / n, (z_top - z_bot) / n
        for i in range(n - 1):
            h = z_top - (i + 1) * rise
            xs = xh + run * (i + 0.5)
            box(b, xs, yc, base, abs(run), w, h - base, STONE)
            box(b, xs, yc, h, abs(run), w - 0.03, 0.035, GRANITE)
            if i % 2 == 0:
                box(b, xs, yc - w / 2 + 0.08, h, 0.09, 0.09, 0.42, WHITE_WALL)
        rod(b, (xh, yc - w / 2 + 0.08, z_top + 0.34), (xf - run, yc - w / 2 + 0.08, z_bot + rise + 0.34), 0.035, WHITE_WALL)
    y1, y2, y3 = Y0 - 0.75, YB - 0.75, YC - 0.75
    # 第一层：从广场两翼下到台地 B 的正中
    for sd in (-1, 1):
        box(b, cx + sd * 9.25, y1, TIER_B - 0.05, 1.5, 1.5, TIER_A - 0.05 - TIER_B + 0.05, STONE)
        box(b, cx + sd * 9.25, y1, TIER_A - 0.05, 1.47, 1.47, 0.04, GRANITE)
        flight(cx + sd * 8.5, cx + sd * 1.6, y1, TIER_A - 0.01, TIER_B, TIER_B - 0.05)
    # 第二层：从台地 B 正中分下两翼到台地 C
    box(b, cx, y2, TIER_C - 0.05, 3.2, 1.5, TIER_B - 0.04 - TIER_C + 0.05, STONE)
    box(b, cx, y2, TIER_B - 0.04, 3.17, 1.47, 0.04, GRANITE)
    for sd in (-1, 1):
        flight(cx + sd * 1.6, cx + sd * 8.5, y2, TIER_B, TIER_C, TIER_C - 0.05)
    # 第三层：从台地 C 正中分下两翼到前场（西边紧挨大桥引桥，这一跑短一些）
    gs = [surface(cx + ox, y3 + oy) for ox in (-7.0, -3.5, 0.0, 3.5, 7.0) for oy in (-0.7, 0.0, 0.7)]
    zg, gb = max(gs) + 0.06, min(gs) - 0.5
    box(b, cx, y3, gb, 3.2, 1.5, TIER_C - 0.04 - gb, STONE)
    box(b, cx, y3, TIER_C - 0.04, 3.17, 1.47, 0.04, GRANITE)
    for sd in (-1, 1):
        flight(cx + sd * 1.6, cx + sd * 7.2, y3, TIER_C, zg, gb)
    # ---- 前场铺地
    box(b, cx, YC - 2.1, gb, 14.6, 1.2, zg - gb, STONE)
    box(b, cx + 0.75, YC - 3.35, gb, 5.5, 1.3, zg - gb, STONE)
    # ---- 牌坊、碑廊、四角的亭子（hall_jn / pavilion_jn 自己会登记避让范围，这里不要：旧位置的已经登记过了）
    n0 = len(KEEP)
    hall_jn(b, cx, YB + 1.15, 3.2, 0.8, 1.1, roof=GOLD, wall=COLUMN, z0=TIER_B, plat=0.1, ridge=0.85)            # 台地 B 正中的牌坊
    hall_jn(b, cx + 0.6, YC - 3.1, 3.0, 0.7, 1.0, roof=GOLD, wall=COLUMN, z0=zg - 0.02, plat=0.1, ridge=0.85)   # 前场的牌坊
    for sd in (-1, 1):
        hall_jn(b, cx + sd * 6.6, YB + 1.2, 3.4, 1.2, 0.8, roof=DARK_TILE, wall=RED_WALL, z0=TIER_B, plat=0.08, ridge=0.9)   # 碑廊
    pavilion_jn(b, X1 - 1.4, Y1 - 1.4, 0.66, 0.9, n=6, z0=TIER_A, roof=GOLD)       # 千禧钟亭
    pavilion_jn(b, X0 + 1.4, Y1 - 1.4, 0.66, 0.9, n=4, z0=TIER_A, roof=GOLD)       # 词亭
    pavilion_jn(b, X1 - 1.4, Y0 + 1.4, 0.66, 0.9, n=6, z0=TIER_A, roof=GOLD)
    pavilion_jn(b, X0 + 1.4, Y0 + 1.4, 0.66, 0.9, n=4, z0=TIER_A, roof=GOLD)
    del KEEP[n0:]
    # ---- 补树：崖脚一圈的树、岩壁上的灌木和小松、东面削坡上的松林、台地和前场的点景树（自己的随机数状态）
    st = random.getstate(); random.seed(1223)
    def clear(x, y):
        s, off = bridge_so(x, y)
        if abs(off) < 2.6 and -52.0 < s < 12.0:
            return False
        return not any(math.hypot(x - kx, y - ky) < kr for (kx, ky, kr) in KEEP if not (kx == TOWER[0] and ky == TOWER[1]))
    for i in range(1500):
        x, y = random.uniform(X0 - 7.5, X1 + 7.5), random.uniform(Y0 - 9.0, Y1 + 7.5)
        d = tower_sd(x, y)
        r1, r2, r3 = random.random(), random.random(), random.uniform(0.0, 1.0)
        if d < 0.9 or d > 7.2 or (XA - 0.8 < x < XB + 0.8 and y < Y0):
            continue
        z = surface(x, y)
        if z < 0.42 or not clear(x, y):
            continue
        slope = math.hypot(surface(x + 0.5, y) - surface(x - 0.5, y), surface(x, y + 0.5) - surface(x, y - 0.5))
        if slope > 1.6:                                          # 岩壁上：贴着岩缝的灌木，偶尔一棵小松
            # 岩壁外面包了一层岩块（crag()），种在原地形表面上的会埋在石头里：推到岩块的正面上
            px, py = CRAG_Q["push"](x, y, z) if (CRAG_Q and r1 < 0.36) else (x, y)
            if r1 < 0.30:
                plant("bush", px, py, 1.0 + 0.8 * r3, z=z - 0.08, force=True)
            elif r1 < 0.36:
                plant("pine", px, py, 0.6 + 0.3 * r3, z=z - 0.12, force=True)
        elif r1 < 0.55:                                          # 崖脚和坡上
            kind = "pine" if r2 < 0.5 else ("tree" if r2 < 0.75 else ("maple" if r2 < 0.88 else "ginkgo"))
            plant(kind, x, y, 1.2 + 0.7 * r3, z=z - 0.05, force=True)
        elif r1 < 0.8:
            plant("bush", x, y, 1.0 + 0.6 * r3, z=z - 0.03, force=True)
    for (kind, x, y, s, z) in (("pine", XA + 0.8, YC + 0.9, 1.3, TIER_C), ("pine", XB - 0.8, YC + 0.9, 1.3, TIER_C),
                               ("maple", XA + 0.9, YB + 0.9, 1.1, TIER_B), ("maple", XB - 0.9, YB + 0.9, 1.1, TIER_B),
                               ("ginkgo", cx + 6.9, YC - 2.9, 1.4, None), ("ginkgo", cx + 9.6, YC - 2.2, 1.3, None)):
        plant(kind, x, y, s, z=(surface(x, y) if z is None else z) - 0.03, force=True)
    random.setstate(st)
    print(f"[yc] tower hill: top {TIER_A:.2f}, tiers {TIER_B:.2f} / {TIER_C:.2f}, forecourt {zg:.2f}")

def feather_forest(i0, i1, seed=2041):
    """打散山林的边界。山林是按"地面高过 1.2 就种"撒的，边界就是一条等高线，齐得像修剪过的绿篱。
    这里在种完以后改：林缘往里几个单位疏掉一些树，往外几个单位疏疏落落地补一些树；
    一张低频噪声决定哪一段往里凹（疏得多、不往外补）、哪一段往外伸（疏得少、补得远），边界就成了犬牙交错的。
    PLANT_REG[i0:i1] 是山林的树。用自己的随机数状态，放在所有种植之后，别处不受影响。"""
    global N_PLANTS
    st = random.getstate(); random.seed(seed)
    C = 1.8                                                      # 粗格子：一格里大约四棵林木，林子内部不会有空格
    X0, Y0, X1, Y1 = ISL
    NX, NY = int((X1 - X0) / C) + 1, int((Y1 - Y0) / C) + 1
    cell = lambda x, y: (int((x - X0) / C), int((y - Y0) / C))
    F = set(cell(q[0], q[1]) for q in PLANT_REG[i0:i1] if q[2] is not None)
    # 岛缘以外和水里的格子不算"林外的空地"：贴着切面和江边的林子保持原样
    OUT = set()
    for i in range(-1, NX + 1):
        for j in range(-1, NY + 1):
            x, y = X0 + (i + 0.5) * C, Y0 + (j + 0.5) * C
            if isl_rho(x, y)[0] > 0.972 or lake_depth(x, y) > -2.5:
                OUT.add((i, j))
    N8 = [(dx, dy) for dx in (-1, 0, 1) for dy in (-1, 0, 1) if dx or dy]
    def spread(src, into, dmax):
        """从 src 往 into 里一圈一圈地量距离（格数）。"""
        d, front = {}, list(src)
        for k in range(1, dmax + 1):
            nxt = []
            for (i, j) in front:
                for (dx, dy) in N8:
                    n = (i + dx, j + dy)
                    if n in into and n not in d:
                        d[n] = k; nxt.append(n)
            front = nxt
        return d
    ALL = set((i, j) for i in range(-1, NX + 1) for j in range(-1, NY + 1))
    OPEN = ALL - F - OUT
    # 往里疏只从山脚的平地量起：坡上的林间空地（亭台周围、山径两侧）不算，否则坡上的林子被疏出一块块光秃的山坡
    FLAT = set(q for q in OPEN if ground(X0 + (q[0] + 0.5) * C, Y0 + (q[1] + 0.5) * C) < 1.25)
    d_in = spread(FLAT, F, 3)                                    # 林子里：离山脚的平地几格
    d_out = spread(F, OPEN, 4)                                   # 空地上：离林子几格
    def tongue(x, y):                                            # 0 = 往里凹，1 = 往外伸
        return min(1.0, max(0.0, (fbm(x * 0.085 + 31.0, y * 0.085 + 17.0, 3) - 0.32) / 0.36))
    # ---- 往里疏
    n_cut = 0
    for k in range(i0, i1):
        x, y, ref = PLANT_REG[k]
        r = random.random()
        d = d_in.get(cell(x, y))
        if ref is None or d is None:
            continue
        if r < (0.55, 0.28, 0.1)[d - 1] * (1.15 - tongue(x, y)) and ground(x, y) < 4.0:
            if WEB:
                PLANTS[ref] = None
            else:
                bpy.data.objects.remove(ref, do_unlink=True)
            PLANT_REG[k] = (x, y, None)
            N_PLANTS -= 1
            n_cut += 1
    # ---- 往外散
    rects = [(q["cx"] - q["hx"] - 0.4, q["cy"] - q["hy"] - 0.4, q["cx"] + q["hx"] + 0.4, q["cy"] + q["hy"] + 0.4) for q in BLOCKS]
    solid_keep = [k for k in KEEP if not any(r[0] < k[0] < r[2] and r[1] < k[1] < r[3] for r in rects)]
    path_pts = []
    for pts in PATHS:
        for (a, c) in zip(pts[:-1], pts[1:]):
            m = max(1, int(math.hypot(c[0] - a[0], c[1] - a[1]) * 2))
            path_pts += [(a[0] + (c[0] - a[0]) * i / m, a[1] + (c[1] - a[1]) * i / m) for i in range(m + 1)]
    near = {}                                                    # 已有的树和山径：新树不贴着它们
    def reg(x, y):
        near.setdefault((int(x // 1.0), int(y // 1.0)), []).append((x, y))
    for q in PLANT_REG:
        if q[2] is not None:
            reg(q[0], q[1])
    for (x, y) in path_pts:
        reg(x, y)
    def crowded(x, y, r=0.62):
        i, j = int(x // 1.0), int(y // 1.0)
        return any(math.hypot(x - qx, y - qy) < r for di in (-1, 0, 1) for dj in (-1, 0, 1) for (qx, qy) in near.get((i + di, j + dj), ()))
    n_add = 0
    for (i, j) in sorted(d_out):
        d = d_out[(i, j)]
        cx, cy = X0 + (i + 0.5) * C, Y0 + (j + 0.5) * C
        reach = 0.5 + 3.6 * tongue(cx, cy)                       # 这一段林缘往外伸几格
        for k in range(4):
            x, y = X0 + (i + random.random()) * C, Y0 + (j + random.random()) * C
            r1, r2, s = random.random(), random.random(), random.uniform(1.0, 1.5)
            if d - 0.5 > reach or r1 > 0.78 * (1.0 - (d - 0.5) / (reach + 0.5)) ** 1.3:
                continue
            ld = lake_depth(x, y)
            if ld > -3.3 or -5.7 < ld < -3.3 or isl_rho(x, y)[0] > 0.972 or no_plant(x, y):
                continue
            if any(q[0] < x < q[2] and q[1] < y < q[3] for q in rects) or any(math.hypot(x - kx, y - ky) < kr for (kx, ky, kr) in solid_keep):
                continue
            if math.hypot(ground(x + 0.6, y) - ground(x - 0.6, y), ground(x, y + 0.6) - ground(x, y - 0.6)) / 1.2 > 2.2 or crowded(x, y):
                continue
            if d <= 2:
                kind = "pine" if r2 < 0.34 else ("tree" if r2 < 0.66 else ("ginkgo" if r2 < 0.82 else ("maple" if r2 < 0.94 else "bush")))
            else:
                kind = "tree" if r2 < 0.5 else ("ginkgo" if r2 < 0.66 else ("maple" if r2 < 0.78 else ("pine" if r2 < 0.88 else "bush")))
            plant(kind, x, y, s * (1.0 - 0.07 * d), force=True)
            reg(x, y)
            n_add += 1
    print(f"[yc] forest edge: thinned {n_cut}, scattered {n_add} (forest cells {len(F)}, edge cells in/out {len(d_in)}/{len(d_out)})")
    random.setstate(st)

def build_scene():
    make_variants()
    island()
    if "--city-only" in argv:                      # 调试：只建岛和现代城区，看楼的做法（街区的取舍和正式的不同；配合 --camfix）
        random.seed(99)
        for q in ((6, -80, 70, -58), (46, -58, 72, -22), (6, 46, 70, 76), (46, 16, 72, 46)):
            city(*q, density=1.0)
        print("[yc] towers:", TOWER_N)
        return
    P_r, L_r = polyline(RIVER)
    TX, TY = 12.0, -6.0
    TZ = ground(TX, TY)

    # ---- 黄鹤楼：台地、三层石台、五层楼阁
    b = B("CraneTower")
    crane_tower(b, TX, TY, TZ)
    b.build()

    # ---- 公园：广场、牌坊、碑廊、亭台、白云阁、鹅池、千禧钟、山径
    b = B("Park")
    box(b, TX, TY, TZ - 0.15, 31.0, 31.0, 0.17, STONE)                                 # 山顶广场的石板
    # 原来摆在这一带的牌坊、碑廊、亭子、后殿，不是悬空就是埋在石台里（词亭干脆立在江里）。
    # 旧位置照原样走一遍，只为登记避让范围（别处的树才不会跟着变），几何丢掉；新的由 tower_hill() 摆在台地上
    old = B("Muted")
    hall_jn(old, TX, TY - 21.5, 3.6, 0.8, 1.1, roof=GOLD, wall=COLUMN, z0=TZ, plat=0.1, ridge=0.85)
    hall_jn(old, TX, TY - 27.5, 3.0, 0.7, 1.0, roof=GOLD, wall=COLUMN, plat=0.1, ridge=0.85)
    for sx in (-1, 1):
        hall_jn(old, TX + sx * 9.5, TY - 16.0, 1.6, 5.5, 0.8, roof=DARK_TILE, wall=RED_WALL, z0=TZ, plat=0.08, ridge=0.9)
    pavilion_jn(old, TX + 9.0, TY + 8.5, 1.2, 0.95, n=6, z0=TZ, roof=GOLD)
    pavilion_jn(old, TX - 9.0, TY + 8.0, 1.0, 0.9, n=4, roof=GOLD)
    hall_jn(old, TX, TY + 11.5, 4.2, 2.0, 1.0, roof=GOLD, double=True, stair=True)
    crag()                                                                            # 石矶的岩块（在 tower_hill 之前：它要把岩壁上的灌木推到岩块表面）
    tower_hill(b)
    bz = crane_tower(b, 44.0, -2.0, ground(44.0, -2.0), stories=3, w=6.5, story_h=1.3, platform=False)   # 白云阁
    pavilion_jn(old, 30.0, -12.0, 1.1, 0.9, n=6, roof=GOLD)                               # 山体补实以后正好挂在崖边，不要了
    pavilion_jn(b, 56.0, 3.0, 1.0, 0.85, n=6)
    pavilion_jn(old, 22.0, 6.0, 1.0, 0.85, n=8, roof=GOLD)                               # 原来埋在石台里，不要了
    hall_jn(b, 34.0, 6.5, 3.2, 1.8, 0.9, wall=RED_WALL)
    hall_jn(b, 50.0, -8.0, 3.0, 1.6, 0.9, double=True, wall=RED_WALL)
    # 辛亥革命武昌起义纪念馆（红楼）：山脚的红砖院落
    compound(b, 30.0, -34.0, 11.0, 7.0, RED_BRICK, nh=1, roof=DARK_TILE)
    # 鹅池
    goose_pond(b, *GOOSE_POND[:2])
    keep(30.0, -18.0, 3.6)
    for k in range(8):
        a = 2 * math.pi * k / 8
        plant("bush", 30.0 + 3.6 * math.cos(a), -18.0 + 3.6 * math.sin(a), random.uniform(1.0, 1.5))
    pavilion_jn(b, 33.8, -18.0, 0.9, 0.8, n=6, roof=GOLD)
    # 山径与台阶
    path(b, [(12.6, -33.9), (9.0, -36.5), (3.0, -40.0), (-2.0, -46.0)])                 # 前场 → 引桥拱下 → 老城
    path(b, [(19.6, -32.0), (26.0, -28.0), (31.5, -21.5), (38.0, -15.0), (44.0, -10.0), (44.0, -6.0)])   # 前场 → 白云阁
    path(b, [(14.0, 14.8), (15.0, 17.5), (20.0, 20.0)])                                    # 山北
    b.build()
    if "--crag-only" in argv:                      # 调试：只建到石矶和公园为止，一分钟内出一张局部图（配合 --camfix）
        return
    # 白云阁周围：原来留了一大圈不种树的范围，山脊上秃了一块浅绿的坡。阁脚 4 个单位以外补上松林和秋色树（自己的随机数状态）
    st = random.getstate(); random.seed(1224)
    for i in range(420):
        ang, rr = random.uniform(0, 2 * math.pi), random.uniform(4.2, 10.0)
        x, y = 44.0 + rr * math.cos(ang), -2.0 + rr * math.sin(ang)
        r1, r2 = random.random(), random.uniform(0.0, 1.0)
        if any(math.hypot(x - kx, y - ky) < kr for (kx, ky, kr) in KEEP if not (kx == 44.0 and ky == -2.0)) or no_plant(x, y):
            continue
        kind = "pine" if r1 < 0.55 else ("tree" if r1 < 0.75 else ("maple" if r1 < 0.88 else "ginkgo"))
        plant(kind, x, y, 1.1 + 0.7 * r2, force=True)
    random.setstate(st)
    for k in range(28):
        a = 2 * math.pi * k / 28
        rr = 16.2 + random.uniform(-0.6, 0.6)
        x, y = TX + rr * math.cos(a), TY + rr * math.sin(a)
        if not blocked(x, y):
            plant("pine" if k % 3 else "tree", x, y, random.uniform(1.5, 2.1))
    for i in range(110):
        x, y = random.uniform(-6, 64), random.uniform(-24, 14)
        if not blocked(x, y) and lake_depth(x, y) < -3:
            plant(random.choice(["pine", "pine", "tree", "maple", "ginkgo", "peach"]), x, y, random.uniform(1.3, 1.9))

    # ---- 武汉长江大桥 + 对岸龟山、电视塔、晴川阁
    b = B("Bridge")
    bridge_piers = yangtze_bridge(b, BRIDGE_P0, BRIDGE_P1)
    b.build()
    b = B("WestBank")
    tv_tower(b, -78.0, 12.0, ground(-78.0, 12.0))
    hall_jn(b, -56.0, 12.0, 3.6, 2.0, 1.1, roof=DARK_TILE, double=True, stair=True)     # 晴川阁
    pavilion_jn(b, -62.0, 20.0, 1.0, 0.85, n=6)
    hall_jn(b, -70.0, 24.0, 3.0, 1.6, 0.9)
    b.build()

    # ---- 滨江大道与江滩：沿两岸的道路、垂柳、草坡
    b = B("Roads")
    for side in (1, -1):
        s = 10.0
        while s < L_r - 10.0:
            x, y, dx, dy = P_r(s)
            nx, ny = -dy, dx
            off = side * (RIVER_HW * (1 + 0.08 * math.sin(y * 0.05 + 1.0)) + 4.5)
            rx, ry = x + nx * off, y + ny * off
            if isl_rho(rx, ry)[0] < 0.97 and ground(rx, ry) < 2.0 and (not blocked(rx, ry) or under_bridge(rx, ry)) and tower_sd(rx, ry) > 4.6:   # 滨江路从引桥第一孔下面穿过，到石矶脚下为止
                rbox(b, rx, ry, ground(rx, ry) - 0.02, 2.4, 1.8, 0.05, ASPHALT, math.atan2(dy, dx))
            s += 2.0
    # 老城街道（近岸南北两片）
    for (x0s, y0s, x1s, y1s) in ((-6, -70, 62, -30), (-2, 18, 62, 78)):
        def street(ax, ay, bx_, by_, z):
            """一条街只铺岸上的部分。原来整条铺过去，北片的街伸到了江面上；横街竖街同高，交叉处顶面重合还渲染成黑方块。"""
            m = max(1, int(math.hypot(bx_ - ax, by_ - ay)))
            run = None
            for i in range(m + 2):
                tt = min(1.0, i / m)
                dry = (i <= m and lake_depth(ax + (bx_ - ax) * tt, ay + (by_ - ay) * tt) < -3.0
                       and isl_rho(ax + (bx_ - ax) * tt, ay + (by_ - ay) * tt)[0] < 0.975)      # 也不伸出沙盘边缘（东北角原来悬出去一截）
                if dry and run is None:
                    run = tt
                elif not dry and run is not None:
                    t1 = min(1.0, (i - 1) / m)
                    if t1 > run:
                        cx, cy = ax + (bx_ - ax) * (run + t1) / 2, ay + (by_ - ay) * (run + t1) / 2
                        ln = math.hypot(bx_ - ax, by_ - ay) * (t1 - run)
                        if abs(bx_ - ax) > abs(by_ - ay):
                            rbox(b, cx, cy, z, ln, 1.6, 0.05, STONE, 0)
                        else:
                            rbox(b, cx, cy, z, 1.6, ln, 0.05, STONE, 0)
                    run = None
        for yy in range(int(y0s) + 6, int(y1s) - 4, 12):
            street(x0s, yy, x1s, yy, 0.27)
        for xx in range(int(x0s) + 8, int(x1s) - 4, 16):
            street(xx, y0s, xx, y1s, 0.274)
    b.build()
    for s in [i * 2.2 for i in range(int(L_r / 2.2))]:
        x, y, dx, dy = P_r(s)
        nx, ny = -dy, dx
        for side in (1, -1):
            off = side * (RIVER_HW * (1 + 0.08 * math.sin(y * 0.05 + 1.0)) + random.uniform(1.2, 2.6))
            tx, ty = x + nx * off, y + ny * off
            if isl_rho(tx, ty)[0] < 0.975 and ground(tx, ty) < 1.5 and not blocked(tx, ty) and random.random() < 0.8:
                plant("willow" if random.random() < 0.7 else "tree", tx, ty, random.uniform(1.4, 1.9))

    # ---- 近岸老城（武昌）与对岸（汉阳）的粉墙黛瓦
    def town(x0s, y0s, x1s, y1s, bw=11.0, bd=9.0, street=2.2, density=0.85):
        """街区式老城：街道网格，每格一个街区（town_block）。"""
        bb = B("Town")
        x = x0s
        while x + bw < x1s:
            y = y0s
            while y + bd < y1s:
                cx, cy = x + bw / 2, y + bd / 2
                ok = (lake_depth(cx, cy) < -4 and ground(cx, cy) < 1.6 and isl_rho(cx, cy)[0] < 0.94
                      and not blocked(cx, cy) and random.random() < density)
                if ok and town_block(bb, x, y, bw, bd, street):
                    BLOCKS.append({"kind": "town", "cx": cx, "cy": cy, "hx": bw / 2 + street * 0.4, "hy": bd / 2 + street * 0.4,
                                   "px": bw + street, "py": bd + street, "bw": bw, "bd": bd, "street": street})
                y += bd + street
            x += bw + street
        bb.build()
    town(-6, -56, 44, -28)
    town(-2, 16, 44, 44)
    town(-92, -40, -62, 50, density=0.6)
    city(6, -80, 70, -58)                      # 武昌南侧高楼
    city(46, -58, 72, -22)
    city(6, 46, 70, 76)                         # 北侧
    city(46, 16, 72, 46)
    city(-102, -72, -64, -42, floors=(4, 10))   # 汉阳
    city(-102, 50, -62, 72, floors=(4, 10))
    grow_quarters()                              # 空旷的平地上补新街区
    print("[yc] towers:", TOWER_N)
    if HOUSES:
        HOUSES[0].build()
    landmarks()                                  # 胜像宝塔、铜雕、纪念碑、红楼前的铜像、晴川饭店、轮渡
    urban_fill()                                 # 路网和地块：街区之间连路，空草地填成学校、球场、公园……
    for i in range(520):
        x, y = random.uniform(-100, 62), random.uniform(-72, 72)
        if lake_depth(x, y) < -3 and ground(x, y) < 1.6 and not blocked(x, y) and isl_rho(x, y)[0] < 0.96:
            plant(random.choice(["tree", "tree", "willow", "bush", "ginkgo", "maple"]), x, y, random.uniform(1.2, 1.8))

    # ---- 江上船只：沿河道中心线
    wake_boats = list(FERRY_WAKES)
    for (s, off, kind, flip) in ((22, -4, 'barge', 0), (36, 6, 'barge', 1), (58, -7, 'cruise', 0), (74, 3, 'barge', 1),
                                 (96, -5, 'barge', 0), (118, 7, 'cruise', 1), (134, -3, 'barge', 0), (150, 5, 'barge', 1),
                                 (44, 11, 'small', 0), (86, -12, 'small', 1), (110, 12, 'small', 0), (174, -9, 'small', 1), (30, 13, 'small', 0)):
        x, y, dx, dy = P_r(s)
        nx, ny = -dy, dx
        px, py = x + nx * off, y + ny * off
        # 江口的船不能压在沙盘边缘上：太靠外的沿河道往里挪（原来画面裁掉了这一段，看不出来）
        while isl_rho(px, py)[0] > 0.88:
            s += 6.0 if s < L_r / 2 else -6.0
            x, y, dx, dy = P_r(s)
            nx, ny = -dy, dx
            px, py = x + nx * off, y + ny * off
        ang = math.atan2(dy, dx) + (math.pi if flip else 0) + random.uniform(-0.08, 0.08)
        if kind == 'barge':
            barge(px, py, ang); wake_boats.append((px, py, ang, 6.5, 1.8))
        elif kind == 'cruise':
            cruise(px, py, ang); wake_boats.append((px, py, ang, 8.5, 2.3))
        else:
            boat(px, py, ang, 1.8, 0.7, canopy=False)
    if not WEB:
        wakes(wake_boats, bridge_piers, (0.362, 0.932))

    # ---- 山林（蛇山、龟山、远山）
    x0, y0, x1, y1 = ISL
    cnt = 0
    nf0 = len(PLANT_REG)
    y = y0 + 1.0
    while y < y1 - 1.0:
        x = x0 + 1.0
        while x < x1 - 1.0:
            xx, yy = x + random.uniform(-0.5, 0.5), y + random.uniform(-0.5, 0.5)
            rho, _, _ = isl_rho(xx, yy)
            if rho < 0.985:
                z, k = terrain(xx, yy)
                if k == 'land' and 1.2 < z < 40.0 and not blocked(xx, yy):
                    zx = ground(xx + 0.6, yy) - ground(xx - 0.6, yy)
                    zy = ground(xx, yy + 0.6) - ground(xx, yy - 0.6)
                    slope = math.hypot(zx, zy) / 1.2
                    dens = 0.85 + 0.3 * (fbm(xx * 0.1 + 2, yy * 0.1 + 4, 3) - 0.5)
                    if slope < 2.2 and random.random() < dens:
                        rr = random.random()
                        kind = "maple" if rr < 0.07 else ("ginkgo" if rr < 0.12 else ("pine" if (z > 4 or rr < 0.65) else "tree"))
                        plant(kind, xx, yy, random.uniform(1.0, 1.6) * (1.0 if z < 10 else 0.85))
                        cnt += 1
            x += 0.9
        y += 0.9
    nf1 = len(PLANT_REG)
    # 平地散树与灌木
    for i in range(900):
        x, y = random.uniform(x0, x1), random.uniform(y0, y1)
        rho, _, _ = isl_rho(x, y)
        if rho > 0.97 or blocked(x, y):
            continue
        z, k = terrain(x, y)
        if k == 'land' and z < 1.2 and lake_depth(x, y) < -2 and random.random() < 0.6:
            plant(random.choice(["tree", "willow", "bush"]), x, y, random.uniform(1.2, 1.7))
    for i in range(1800):
        x, y = random.uniform(x0, x1), random.uniform(y0, y1)
        if isl_rho(x, y)[0] > 0.97 or blocked(x, y):
            continue
        z, k = terrain(x, y)
        if k == 'land' and z < 9.0 and -16 < lake_depth(x, y) < -0.8 and random.random() < 0.7:
            plant("bush", x, y, random.uniform(0.9, 1.6))
    feather_forest(nf0, nf1)                     # 打散山林的边界（放在所有种植之后）
    print(f"[yc] hill trees={cnt}, plants total={N_PLANTS}")


# ----------------------------------------------------------------------------- 相机 / 灯光 / 雾 / 背景
CAM = {}
def fit_camera(cam, target, hx, hy, pitch, dist, fill=(0.95, 0.93)):
    """保持方位和俯角不变，平移视线落点、调整距离，让整个沙盘（含切面的尖底和楼顶）落在画面里并居中。
    原来落点和距离是手调的：沙盘左、右、下三边都伸出了画面。和故宫的 fit_camera 同一做法，这里顶点多，用 numpy 投影。"""
    import numpy as np
    bpy.context.view_layer.update()
    chunks = []
    for ob in COL.objects:
        if ob.type != 'MESH' or ob.name.split('.')[0] in ("Backdrop", "Haze", "RiverMist"):
            continue
        if ob.name.split('.')[0] == "Island":
            co = np.empty(len(ob.data.vertices) * 3)
            ob.data.vertices.foreach_get("co", co)               # 岛体用真实顶点（包围盒的底角远大于尖底）
            chunks.append(co.reshape(-1, 3))
        else:
            mw = ob.matrix_world
            chunks.append(np.array([tuple(mw @ mathutils.Vector(c)) for c in ob.bound_box]))
    pts = np.vstack(chunks)
    target = mathutils.Vector(target)
    k = cam.data.lens / cam.data.sensor_width
    asp = 2048 / 1792
    for _ in range(12):
        loc = mathutils.Vector((target.x + hx * dist * math.cos(pitch), target.y + hy * dist * math.cos(pitch),
                                target.z + dist * math.sin(pitch)))
        m3 = (target - loc).to_track_quat('-Z', 'Y').to_matrix()
        q = (pts - np.array(loc)) @ np.array(m3)                # 相机坐标：x 右，y 上，-z 前
        u = 0.5 + k * q[:, 0] / -q[:, 2]
        v = 0.5 + k * asp * q[:, 1] / -q[:, 2]
        u0, u1, v0, v1 = float(u.min()), float(u.max()), float(v.min()), float(v.max())
        W = dist / k
        H = W / asp
        target += m3.col[0] * ((u0 + u1) / 2 - 0.5) * W + m3.col[1] * ((v0 + v1) / 2 - 0.5) * H
        dist *= max((u1 - u0) / fill[0], (v1 - v0) / fill[1])
    cam.location = (target.x + hx * dist * math.cos(pitch), target.y + hy * dist * math.cos(pitch),
                    target.z + dist * math.sin(pitch))
    cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
    print(f"[yc] camera fit: target=({target.x:.2f}, {target.y:.2f}, {target.z:.2f}) dist={dist:.1f} "
          f"u={u0:.3f}..{u1:.3f} v={v0:.3f}..{v1:.3f}")
    return tuple(target), dist

def setup_camera_lights():
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 45
    cam_data.sensor_width = 36
    cam = bpy.data.objects.new("Camera", cam_data)
    COL.objects.link(cam)
    target = (-4.0, -9.0, 0.0)
    az = math.radians(36)
    dist = 232.0
    pitch = math.radians(36)
    FIX = "--camfix" in argv                       # 调试：直接给视线落点和距离（--crag-only 时沙盘不全，自动取景会跑）
    if FIX:
        i = argv.index("--camfix")
        target, dist = tuple(float(v) for v in argv[i + 1:i + 4]), float(argv[i + 4])
    hx, hy = math.sin(az), -math.cos(az)
    cam.location = (target[0] + hx * dist * math.cos(pitch), target[1] + hy * dist * math.cos(pitch),
                    target[2] + dist * math.sin(pitch))
    direction = mathutils.Vector(target) - cam.location
    cam.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    scene.camera = cam
    if "--nofit" not in argv and not FIX:
        target, dist = fit_camera(cam, target, hx, hy, pitch, dist)
    CAM.update(target=[round(v, 2) for v in target], dist=round(dist, 1))
    focus = bpy.data.objects.new("Focus", None)
    focus.location = (0.0, -6.0, 0.5)
    COL.objects.link(focus)
    cam_data.dof.use_dof = True
    cam_data.dof.focus_object = focus
    cam_data.dof.aperture_fstop = 1.1

    # 晨光：东北偏东、仰角 26°，偏暖
    sun_data = bpy.data.lights.new("Sun", 'SUN')
    sun_data.energy = SUN_ENERGY
    sun_data.color = SUN_COL
    sun_data.angle = math.radians(2.5)
    sun = bpy.data.objects.new("Sun", sun_data)
    COL.objects.link(sun)
    sun.rotation_euler = mathutils.Euler((math.radians(90 - SUN_EL), 0, math.radians(318)), 'XYZ')   # 西南方低角度金色阳光
    if "--sunonly" in argv:
        sun_data.energy = 1.6
    fill_data = bpy.data.lights.new("Fill", 'AREA')
    fill_data.energy = FILL_ENERGY
    fill_data.size = 220
    fill_data.color = FILL_COL
    fill = bpy.data.objects.new("Fill", fill_data)
    COL.objects.link(fill)
    fill.location = (-220, 60, 180)
    d = mathutils.Vector((0, 0, 0)) - fill.location
    fill.rotation_euler = d.to_track_quat('-Z', 'Y').to_euler()
    if "--sunonly" in argv:
        fill_data.energy = 0.0

    world = bpy.data.worlds.new("World")
    scene.world = world
    world.use_nodes = True
    wnt = world.node_tree
    bg = wnt.nodes["Background"]
    hdr = os.path.normpath(os.path.join(HERE, "..", "assets", "polyhaven", "hdris", "belfast_sunset_puresky_2k.hdr"))
    if os.path.exists(hdr) and "--nohdri" not in argv:
        # HDRI 天空提供环境光与水面倒影；把 HDRI 里的太阳转到主光方向（东北偏东，方位 28°）
        img = bpy.data.images.load(hdr, check_existing=True)
        u = hdri_sun_u(img)
        rot = (360.0 * u - 225.0) if u is not None else 0.0
        env = wnt.nodes.new("ShaderNodeTexEnvironment")
        env.image = img
        wtc = wnt.nodes.new("ShaderNodeTexCoord")
        wmp = wnt.nodes.new("ShaderNodeMapping")
        wmp.inputs["Rotation"].default_value = (0, 0, math.radians(rot))
        wnt.links.new(wtc.outputs["Generated"], wmp.inputs["Vector"])
        wnt.links.new(wmp.outputs["Vector"], env.inputs["Vector"])
        wnt.links.new(env.outputs["Color"], bg.inputs["Color"])
        bg.inputs["Strength"].default_value = 0.03 if "--sunonly" in argv else SKY_STR
        print(f"[yc] hdri sun u={u} rot={rot:.1f}")
    else:
        bg.inputs["Color"].default_value = (0.80, 0.87, 0.95, 1)
        bg.inputs["Strength"].default_value = 0.03 if "--sunonly" in argv else 0.2

    # 纯净背景：只对相机可见的自发光背板（冷调浅灰绿渐变）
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
    rp = ramp(nt, [(0.0, (0.90, 0.85, 0.72)), (1.0, (0.94, 0.90, 0.79))])
    nt.links.new(tc.outputs["Object"], mp.inputs["Vector"])
    nt.links.new(mp.outputs["Vector"], grad.inputs["Vector"])
    nt.links.new(grad.outputs["Fac"], rp.inputs["Fac"])
    nt.links.new(rp.outputs["Color"], emit.inputs["Color"])
    nt.links.new(emit.outputs["Emission"], nt.nodes["Material Output"].inputs["Surface"])
    me = bpy.data.meshes.new("Backdrop")
    S = 1800.0
    me.from_pydata([(-S, -S, 0), (S, -S, 0), (S, S, 0), (-S, S, 0)], [], [(0, 1, 2, 3)])
    me.materials.append(bd)
    plane = bpy.data.objects.new("Backdrop", me)
    COL.objects.link(plane)
    view_dir = (mathutils.Vector(target) - cam.location).normalized()
    plane.location = cam.location + view_dir * 800.0
    plane.rotation_euler = view_dir.to_track_quat('Z', 'Y').to_euler()
    for attr in ("visible_diffuse", "visible_glossy", "visible_transmission", "visible_volume_scatter", "visible_shadow"):   # 倒影由 HDRI 天空提供
        if hasattr(plane, attr):
            setattr(plane, attr, False)

def hdri_sun_u(img):
    """在等距柱状 HDRI 里找最亮像素的 u 坐标（0..1），用于对齐太阳方位。"""
    try:
        import numpy as np
        w, h = img.size
        px = np.array(img.pixels[:], dtype=np.float32).reshape(h, w, 4)
        lum = px[:, :, 0] * 0.3 + px[:, :, 1] * 0.59 + px[:, :, 2] * 0.11
        j, i = np.unravel_index(int(np.argmax(lum)), lum.shape)
        return i / w
    except Exception as e:
        print("[yc] hdri sun search failed:", e)
        return None

def volume_box(name, x0, y0, z0, x1, y1, z1, density, color, aniso, gradient=None, noise_scale=0.0):
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    nt = m.node_tree
    for n in list(nt.nodes):
        if n.type != 'OUTPUT_MATERIAL':
            nt.nodes.remove(n)
    out = nt.nodes["Material Output"]
    sc = nt.nodes.new("ShaderNodeVolumeScatter")
    sc.inputs["Color"].default_value = (*color, 1)
    sc.inputs["Anisotropy"].default_value = aniso
    if gradient is not None:
        tc = nt.nodes.new("ShaderNodeTexCoord")
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        nt.links.new(tc.outputs["Object"], sep.inputs["Vector"])
        dens = map_range(nt, sep.outputs["Z"], density, 0.0, gradient[0], gradient[1])
        if noise_scale > 0:
            nz = nt.nodes.new("ShaderNodeTexNoise")
            nz.inputs["Scale"].default_value = noise_scale
            nz.inputs["Detail"].default_value = 2.0
            nt.links.new(tc.outputs["Object"], nz.inputs["Vector"])
            mul = nt.nodes.new("ShaderNodeMath"); mul.operation = 'MULTIPLY'
            nt.links.new(dens, mul.inputs[0])
            nt.links.new(map_range(nt, nz.outputs["Fac"], 0.3, 1.5), mul.inputs[1])
            dens = mul.outputs[0]
        nt.links.new(dens, sc.inputs["Density"])
    else:
        sc.inputs["Density"].default_value = density
    nt.links.new(sc.outputs["Volume"], out.inputs["Volume"])
    v, f = box_geo((x0 + x1) / 2, (y0 + y1) / 2, z0, x1 - x0, y1 - y0, z1 - z0)
    me = bpy.data.meshes.new(name)
    me.from_pydata(v, [], f)
    me.materials.append(m)
    ob = bpy.data.objects.new(name, me)
    COL.objects.link(ob)
    if hasattr(ob, "visible_shadow"):
        ob.visible_shadow = False
    return ob

def setup_mist():
    if NOMIST:
        return
    x0, y0, x1, y1 = ISL
    # 湖面薄雾：贴水低雾，随高度消散，带斑块（远景空气透视改在材质里按视距混色，见 add_fog）
    volume_box("RiverMist", -84, -100, -0.6, 48, 100, 1.5, 0.014, (0.95, 0.92, 0.85), 0.4, gradient=(-0.6, 1.5), noise_scale=0.035)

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
    scene.cycles.transmission_bounces = 4
    scene.cycles.volume_bounces = 0
    scene.cycles.volume_step_rate = 4.0
    scene.cycles.volume_max_steps = 48
    scene.cycles.transparent_max_bounces = 24   # 密林里 alpha 叶片层数多，太低会把树冠和树下算成黑色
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
    vs.view_transform = 'Standard'   # AgX/Filmic 会把浅色背景板压灰、绿色变闷
    vs.look = 'None'
    vs.exposure = EXPOSURE
    vs.gamma = 1.0
    scene.render.filter_size = 1.6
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
build_scene()
setup_camera_lights()
print(f"[yc] scene built in {time.time() - t0:.1f}s, objects={len(COL.objects)}")
if WEB:
    # 网页版：导出 glb + scene.json（见 tools/diorama_export.py）；树木为实例数据，网页里用卡片树
    CRAG_WEB = float(arg("--cragweb", 0.8))      # 岩块顶点色的整体亮度（顶点色存成 8 位，最大到 1）
    sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "tools")))
    import diorama_export as de
    def _vcol(mn, ob, co, nrm, vi=None):
        if mn not in ("Terrain", "LakeBed", "EarthCut", "CragRock"):
            return None
        if co is None:
            return (1, 1, 1)
        if mn == "CragRock":
            # 石矶的岩块：每块的深浅在逐顶点属性 rockc 里；雨痕、苔、贴水的湿色在成图里由材质加，这里写进顶点色
            c = ob.data.attributes["rockc"].data[vi].vector
            k = 1.0 - 0.42 * de.smooth01((0.50 - de.fbm(co.x * 1.7 + co.y * 0.9, co.z * 0.13 + 3.0, 3)) / 0.14)
            k *= 0.5 + 0.5 * de.smooth01((co.z - 0.05) / 0.65)
            m = de.smooth01((nrm.z - 0.55) / 0.3) * (0.3 + 0.7 * de.smooth01((de.fbm(co.x * 1.5, co.y * 1.5, 2) - 0.36) / 0.2))
            moss = (0.30, 0.40, 0.17)
            return tuple(min(1.0, CRAG_WEB * (c[i] * k * (1 - m) + moss[i] * m)) for i in range(3))
        if mn == "EarthCut":
            return de.strata(co.z)
        if mn == "LakeBed":
            return de.ramp([(0.0, (0.05, 0.20, 0.15)), (0.6, (0.20, 0.42, 0.28)), (1.0, (0.60, 0.60, 0.44))], (co.z + 1.8) / 1.7)
        f = de.smooth01((co.z - 0.9) / 2.5)
        hi = (0.42, 0.50, 0.40) if nrm.z < 0.45 else (0.45, 0.62, 0.42)
        lo = (1.0, 1.0, 0.85)
        c = tuple(lo[i] + (hi[i] - lo[i]) * f for i in range(3))
        kb = de.smooth01((0.29 - co.z) / 0.14)        # 江岸：水线以上一道湿泥护坡（成图里是材质按高度渐变，这里写进顶点色）
        bank = (1.0, 0.70, 0.60)
        return tuple(c[i] + (bank[i] - c[i]) * kb for i in range(3))
    de.export_scene(arg("--export-glb", os.path.join(HERE, "web")), {"Backdrop", "Haze", "RiverMist"}, _vcol, uv_scale=1.0, extra={
        "title": "武汉黄鹤楼", "unit_m": 12,
        "camera": {"target": CAM["target"], "az": 36, "dist": CAM["dist"], "pitch": 36, "lens": 45, "min_dist": 50, "max_dist": 600},
        "sun": {"euler_deg": [90 - SUN_EL, 0, 318], "color": [SUN_COL[0], round(SUN_COL[1] - 0.01, 3), round(SUN_COL[2] - 0.02, 3)],
                "strength": round(3.6 * SUN_ENERGY / 3.8, 2)},
        "backdrop": [[0.90, 0.85, 0.72], [0.94, 0.90, 0.79]],
        "water": ["RiverWater"], "bounds": list(ISL), "shadow_half": 115, "fog": [0.92, 0.88, 0.78],
        # 有 lake 字段时，网页版的江面用 LakeSurface（水体色 + 倒影 + 风痕），不再是 three.js 自带的 Water
        # 水色比成图材质里的深四成、天空倒影压弱（skyGain）：照搬成图的数值，网页上江面是一片发白的奶油色
        "lake": {"pscale": 1.0, "ripple": 0.22, "glitter": 0.0, "clear": 0.0, "reflRange": [0.14, 0.60], "distortion": 0.018, "skyGain": 0.42,
                 "colDeep": [0.150, 0.172, 0.104], "colNear": [0.180, 0.195, 0.112], "colShore": [0.27, 0.245, 0.145]},
        "hdri": "belfast_sunset_puresky_1k.hdr",
        # 网页版的灯光和薄雾（查看器默认值见 src/diorama/Viewer.js 的 LIGHT）：成图是带雾的金色晨光
        "light": {"sun": 3.0, "hemi": 0.8, "env": 0.55, "exposure": 0.88, "fogNear": 0.75, "fogFar": 2.5},
        # 网页版的窗玻璃压暗：玻璃本身是很浅的蓝灰，成图里靠反射天空显深，网页里贴在白墙上看不出窗格
        # 楼面也压暗：这几种面材底色都很浅（0.5–0.86），成图是夕照、明暗面分明，网页的光照下整栋楼冲成白色，
        # 远看城区就是一片白方块。压到成图里受光面的灰米色；玻璃再压一档、少映一点天空，窗格才显得出来
        "mat": {"Glass": {"metalness": 0.3, "roughness": 0.25, "envMapIntensity": 0.3, "tint": [0.135, 0.153, 0.18]},
                "Facade": {"tint": [0.50, 0.50, 0.49]}, "Facade2": {"tint": [0.50, 0.49, 0.47]},
                "Facade3": {"tint": [0.60, 0.60, 0.60]}, "Facade4": {"tint": [0.55, 0.55, 0.55]},
                "FenQiang": {"tint": [0.7, 0.7, 0.7]}, "Concrete": {"tint": [0.68, 0.68, 0.68]}, "StonePaving": {"tint": [0.756, 0.756, 0.72]}},
        "plants": [q for q in PLANTS if q is not None], "plant_kinds": {k: len(v) for k, v in LIB_TREES.items()},
        "plant_src": {"peach": "willow", "maple": "tree", "ginkgo": "tree"},
        "plant_tint": {"peach": "rgba(245,150,175,0.72)", "maple": "rgba(165,58,28,0.68)", "ginkgo": "rgba(216,164,50,0.70)"}, "plant_billboard": True,
        "plant_light": {"sunGain": 0.8, "ambSky": [0.31, 0.31, 0.29], "ambGround": [0.15, 0.14, 0.1], "sat": 0.92, "ao": 0.45}})
    print(f"[yc] web export done in {time.time() - t0:.1f}s, plants={len(PLANTS)}")
else:
    setup_mist()
    setup_render()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if SAVE_BLEND:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.splitext(OUT)[0] + ".blend")
    t1 = time.time()
    bpy.ops.render.render(write_still=True)
    print(f"[yc] rendered {OUT} in {time.time() - t1:.1f}s ({PCT}% / {SAMPLES} spp)")