# -*- coding: utf-8 -*-
"""
杭州西湖微缩立体景观（沙盘）— 过程化生成 + Cycles 渲染（Blender 5.x, headless）

用法：
  "D:/install/blender/blender.exe" --background --python west-lake/build_west_lake.py -- \
      [--pct 100] [--samples 128] [--out west-lake/output/west_lake/west_lake.png] [--save] [--nomist]
      [--sunonly] [--border x0 y0 x1 y1]

单位：1 个 Blender 单位 ≈ 25 米。y 轴正方向为北，x 轴正方向为东。湖面 z = 0。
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
OUT = os.path.abspath(arg("--out", os.path.join(HERE, "output", "west_lake", "west_lake.png")))
SAVE_BLEND = "--save" in argv
NOMIST = "--nomist" in argv
WEB = "--export-glb" in argv          # 网页导出模式：树木只记录实例数据，不加载模型
PLANTS = []                           # [kind, variant, x, y, z, height, rot]
random.seed(7)

bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
COL = bpy.data.collections.new("WestLake")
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
REED = principled("Reed", (0.70, 0.60, 0.34), rough=0.85, bevel=0)
GREY_TILE2 = tile_material("HuiWa", (0.33, 0.34, 0.36), (0.46, 0.47, 0.49), rough=0.6, coat=0.1)
FACADE3 = principled("Facade3", (0.50, 0.54, 0.58), rough=0.75)
KERB = principled("Kerb", (0.66, 0.65, 0.60), rough=0.9, bevel=0)
FLAT_ROOF = principled("FlatRoof", (0.26, 0.26, 0.25), rough=0.95, bevel=0)
# 山岩：原来是浅灰色（0.46 上下），太阳一照，林窗里是一把发白的圆球。压深到林下岩石的灰褐色
ROCK = noise_mix(principled("HillRock", (0.31, 0.30, 0.27), rough=0.9, bevel=0.04), (0.23, 0.22, 0.20), (0.40, 0.38, 0.34), 6.0, detail=5.0, bump=0.5)
HEDGE = principled("Hedge", (0.15, 0.30, 0.11), rough=0.9, bevel=0)
CARS = [principled(f"Car{i}", c, rough=0.3, coat=0.6, bevel=0) for i, c in enumerate(
    ((0.85, 0.85, 0.85), (0.62, 0.64, 0.67), (0.07, 0.07, 0.08), (0.60, 0.08, 0.06), (0.14, 0.20, 0.40), (0.76, 0.70, 0.58)))]
FLOWERS = [principled("FlowerR", (0.80, 0.08, 0.10), rough=0.7, bevel=0), principled("FlowerY", (0.95, 0.75, 0.12), rough=0.7, bevel=0),
           principled("FlowerP", (0.90, 0.45, 0.60), rough=0.7, bevel=0), principled("FlowerW", (0.92, 0.92, 0.86), rough=0.7, bevel=0)]
REED_HEAD = principled("ReedHead", (0.60, 0.48, 0.28), rough=0.9, bevel=0)
# 船只尾迹：白沫带，沿 UV.u 向后淡出、横向两侧羽化、噪波打碎
WAKE = principled("Wake", (0.86, 0.90, 0.90), rough=0.55, spec=0.3, bevel=0)
nt = WAKE.node_tree
_p = nt.nodes["Principled BSDF"]
_sep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["UV"], _sep.inputs["Vector"])
_fu = nt.nodes.new("ShaderNodeMath"); _fu.operation = 'POWER'; _fu.inputs[1].default_value = 1.7
nt.links.new(map_range(nt, _sep.outputs["X"], 1.0, 0.0), _fu.inputs[0])
_fv = nt.nodes.new("ShaderNodeMath"); _fv.operation = 'MULTIPLY'
nt.links.new(_sep.outputs["Y"], _fv.inputs[0]); nt.links.new(map_range(nt, _sep.outputs["Y"], 4.0, 0.0), _fv.inputs[1])
_fn = noise(nt, 26.0, 4.0, distortion=1.2)
_a1 = nt.nodes.new("ShaderNodeMath"); _a1.operation = 'MULTIPLY'
nt.links.new(_fu.outputs[0], _a1.inputs[0]); nt.links.new(_fv.outputs[0], _a1.inputs[1])
_a2 = nt.nodes.new("ShaderNodeMath"); _a2.operation = 'MULTIPLY'
_wn = map_range(nt, _fn.outputs["Fac"], 0.0, 1.0, 0.42, 0.78); _wn.node.clamp = True
nt.links.new(_a1.outputs[0], _a2.inputs[0]); nt.links.new(_wn, _a2.inputs[1])
_al = map_range(nt, _a2.outputs[0], 0.0, 0.62); _al.node.clamp = True
nt.links.new(_al, _p.inputs["Alpha"])
ASPHALT = principled("Asphalt", (0.30, 0.30, 0.29), rough=0.95)
CONCRETE = principled("Concrete", (0.62, 0.62, 0.60), rough=0.85)
GLASS = principled("Glass", (0.30, 0.40, 0.50), rough=0.15, metal=0.6, spec=0.8)
FACADE = noise_mix(principled("Facade", (0.60, 0.58, 0.54), rough=0.75), (0.54, 0.52, 0.48), (0.67, 0.65, 0.60), 6.0)
FACADE2 = principled("Facade2", (0.64, 0.58, 0.47), rough=0.75)
# 湖滨后面的现代楼房：是背景，颜色压低（灰米、暖白、蓝灰、褐色面砖），低角度的晨光下不烧白；窗玻璃要够深，窗格才读得出来
T_BEIGE = noise_mix(principled("TowerBeige", (0.50, 0.46, 0.39), rough=0.8, bevel=0), (0.45, 0.41, 0.35), (0.55, 0.51, 0.44), 5.0)
T_WARM = noise_mix(principled("TowerWarm", (0.60, 0.57, 0.51), rough=0.8, bevel=0), (0.55, 0.52, 0.46), (0.65, 0.62, 0.56), 5.0)
T_GREY = principled("TowerGrey", (0.40, 0.43, 0.46), rough=0.65, bevel=0)
T_BRICK = noise_mix(principled("TowerBrick", (0.46, 0.35, 0.28), rough=0.85, bevel=0), (0.41, 0.31, 0.25), (0.51, 0.40, 0.32), 8.0)
T_FRAME = principled("TowerFrame", (0.50, 0.52, 0.54), rough=0.5, bevel=0)
T_ROOF = principled("TowerRoof", (0.19, 0.19, 0.18), rough=0.95, bevel=0)
T_PLANT = principled("TowerPlant", (0.40, 0.40, 0.38), rough=0.8, bevel=0)
BALCONY = principled("Balcony", (0.64, 0.62, 0.57), rough=0.8, bevel=0)
WIN_GLASS = principled("WindowGlass", (0.05, 0.08, 0.11), rough=0.12, spec=0.7, bevel=0)
CURTAIN_B = principled("CurtainBlue", (0.13, 0.22, 0.30), rough=0.14, metal=0.55, spec=0.8, bevel=0)
CURTAIN_G = principled("CurtainGreen", (0.14, 0.24, 0.25), rough=0.14, metal=0.55, spec=0.8, bevel=0)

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
_rp = ramp(nt, [(0.3, (0.88, 0.80, 0.52)), (0.7, (1.04, 0.94, 0.70))])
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
_lawn_tint = ramp(nt, [(0.3, (0.90, 0.84, 0.56)), (0.7, (1.06, 0.98, 0.72))])
nt.links.new(_n1.outputs["Fac"], _lawn_tint.inputs["Fac"])
_grass_col = mul_color(nt, _gc.outputs["Color"], _lawn_tint.outputs["Color"])
# 大尺度斑驳：约四分之一面积偏枯黄/踩踏色，去掉"一张草皮贴图"的感觉
_mot = noise(nt, 0.06, 2.0, distortion=0.5)
_motf = map_range(nt, _mot.outputs["Fac"], 0.0, 1.0, 0.56, 0.74); _motf.node.clamp = True
_grass_col = mix_rgb(nt, _grass_col, mul_color(nt, _grass_col, rgb(nt, (0.92, 0.82, 0.58))), _motf, 'MIX')
_hr = ramp(nt, [(0.0, (0.15, 0.19, 0.09)), (0.4, (0.13, 0.17, 0.09)), (1.0, (0.15, 0.17, 0.10))])
nt.links.new(map_range(nt, _sep.outputs["Z"], 0.0, 1.0, 1.5, 22.0), _hr.inputs["Fac"])
_mn = noise(nt, 0.25, 5.0)
_mount_col = mul_color(nt, _hr.outputs["Color"], map_range(nt, _mn.outputs["Fac"], 0.72, 1.22))
_mount_col = mix_rgb(nt, _mount_col, mul_color(nt, _grass_col, rgb(nt, (0.50, 0.47, 0.36))), 0.6, 'MIX')
_geo = nt.nodes.new("ShaderNodeNewGeometry")
_nsep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(_geo.outputs["Normal"], _nsep.inputs["Vector"])
_slope = map_range(nt, _nsep.outputs["Z"], 1.0, 0.0, 0.22, 0.45)
_rock_col = mul_color(nt, rgb(nt, (0.25, 0.26, 0.22)), map_range(nt, _mn.outputs["Fac"], 0.8, 1.15))
_mcol = mix_rgb(nt, _mount_col, _rock_col, _slope, 'MIX')
_zf = map_range(nt, _sep.outputs["Z"], 0.0, 1.0, 0.9, 3.4)
_fac = mix_rgb(nt, _grass_col, _mcol, _zf, 'MIX')
nt.links.new(_fac, _p.inputs["Base Color"])
_mbump = noise(nt, 1.2, 6.0)
_bn2 = bump_node(nt, _mbump.outputs["Fac"], 0.45, 0.6)
tex_bump(nt, _gd, 0.6, 0.06, prev_normal=_bn2.outputs["Normal"])

# 湖床：浅处沙色，深处墨绿
LAKEBED = principled("LakeBed", (0.30, 0.42, 0.30), rough=0.9, bevel=0)
nt = LAKEBED.node_tree
_sep = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _sep.inputs["Vector"])
_br = ramp(nt, [(0.0, (0.04, 0.08, 0.10)), (0.6, (0.08, 0.16, 0.17)), (1.0, (0.34, 0.36, 0.28))])
nt.links.new(map_range(nt, _sep.outputs["Z"], 0.0, 1.0, -1.8, -0.1), _br.inputs["Fac"])
_bn = noise(nt, 0.5, 4.0)
nt.links.new(mul_color(nt, _br.outputs["Color"], map_range(nt, _bn.outputs["Fac"], 0.8, 1.15)), nt.nodes["Principled BSDF"].inputs["Base Color"])
_bd = tex_node(nt, "Grass004", "Displacement", 0.6, 'Object')
tex_bump(nt, _bd, 0.5, 0.08)

# 湖水：真实水面没有"漫反射表面"。水体颜色来自浑浊水体的散射（用平法线的漫反射近似，不随波纹明暗，
# 仍能接收投影），其上是菲涅耳加权的镜面倒影（天空、山、树、建筑），波纹只扰动倒影；风痕条带决定
# 哪里平静如镜、哪里被吹皱；近岸水浅处略透出湖床。Principled 节点仅保留给网页导出读取颜色，不参与渲染。
WATER = principled("LakeWater", (0.18, 0.27, 0.32), rough=0.03, spec=0.85, bevel=0)
nt = WATER.node_tree
_p = nt.nodes["Principled BSDF"]
_out = nt.nodes["Material Output"]
for _l in [l for l in nt.links if l.to_node == _out]:
    nt.links.remove(_l)
def _mrc(sock, lo, hi, fmin=0.0, fmax=1.0):
    """带钳位的 Map Range（钳位只限制在目标范围内，所以阈值要放在 From 范围里）。"""
    s = map_range(nt, sock, lo, hi, fmin, fmax); s.node.clamp = True
    return s
def _math(op, a, b=None):
    n = nt.nodes.new("ShaderNodeMath"); n.operation = op
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]
# 顶点属性：R = shore（0 开阔 → 1 岸线，2.6 单位内），G = deep（0 岸边 → 1 湖心，14 单位内）
_sa = nt.nodes.new("ShaderNodeAttribute"); _sa.attribute_name = "shore"
_sc = nt.nodes.new("ShaderNodeSeparateColor")
nt.links.new(_sa.outputs["Color"], _sc.inputs["Color"])
_sh, _deep = _sc.outputs[0], _sc.outputs[1]
# 风痕：沿风向拉长的条带噪波，calm = 1 处平静如镜
_wm = nt.nodes.new("ShaderNodeMapping")
_wm.inputs["Rotation"].default_value = (0, 0, math.radians(24))
_wm.inputs["Scale"].default_value = (0.022, 0.075, 1.0)
nt.links.new(texcoord(nt).outputs["Object"], _wm.inputs["Vector"])
_wp = nt.nodes.new("ShaderNodeTexNoise")
_wp.inputs["Scale"].default_value = 1.0; _wp.inputs["Detail"].default_value = 3.0
_wp.inputs["Distortion"].default_value = 0.8
nt.links.new(_wm.outputs["Vector"], _wp.inputs["Vector"])
_calm = _mrc(_wp.outputs["Fac"], 0.0, 1.0, 0.44, 0.60)
_ruf = _math('SUBTRACT', 1.0, _calm)                         # 1 = 被风吹皱
# 波纹：大涌动 + 风吹细波 + 斜向波列；强度随风痕变化
_w1 = noise(nt, 0.5, 3.0, distortion=0.6)
_b1 = bump_node(nt, _w1.outputs["Fac"], 0.10, 0.6)
_w2 = noise(nt, 3.2, 4.0, distortion=0.3)
_b2 = bump_node(nt, _w2.outputs["Fac"], 0.2, 0.12, prev_normal=_b1.outputs["Normal"])
nt.links.new(_mrc(_ruf, 0.03, 0.30), _b2.inputs["Strength"])
_wave = nt.nodes.new("ShaderNodeTexWave")
_wave.wave_type = 'BANDS'; _wave.bands_direction = 'DIAGONAL'
_wave.inputs["Scale"].default_value = 1.1
_wave.inputs["Distortion"].default_value = 9.0
_wave.inputs["Detail"].default_value = 3.0
_wave.inputs["Detail Scale"].default_value = 2.0
nt.links.new(texcoord(nt).outputs["Object"], _wave.inputs["Vector"])
_b3 = bump_node(nt, _wave.outputs["Fac"], 0.1, 0.08, prev_normal=_b2.outputs["Normal"])
nt.links.new(_mrc(_ruf, 0.02, 0.16), _b3.inputs["Strength"])
_nrm = _b3.outputs["Normal"]
# 水体颜色：湖心深、岸边浅，随风痕略变；岸线细碎白沫
_deepc = mix_rgb(nt, rgb(nt, (0.135, 0.195, 0.190)), rgb(nt, (0.070, 0.130, 0.155)), _deep, 'MIX')
_bodyc = mix_rgb(nt, _deepc, rgb(nt, (0.250, 0.290, 0.235)), _mrc(_sh, 0.0, 0.7), 'MIX')
_bn = noise(nt, 0.09, 3.0, distortion=0.6)                    # 水色的大尺度不均匀（悬浮物、水草）
_bodyc = mul_color(nt, _bodyc, map_range(nt, _bn.outputs["Fac"], 0.80, 1.18))
_fn = noise(nt, 9.0, 3.0, distortion=0.4)
_ff = _math('MULTIPLY', _mrc(_fn.outputs["Fac"], 0.0, 1.0, 0.60, 1.0), _mrc(_sh, 0.0, 0.8, 0.65, 1.0))
_bodyc = mix_rgb(nt, _bodyc, rgb(nt, (0.84, 0.87, 0.86)), _ff, 'MIX')
_body = nt.nodes.new("ShaderNodeBsdfDiffuse")                 # 不接法线：用平面法线，波纹不产生"浮雕"明暗
nt.links.new(_bodyc, _body.inputs["Color"])
# 镜面倒影：粗糙度随风痕；反射权重 = 菲涅耳（按波纹法线）拉伸到俯视也看得见倒影的范围
_gl = nt.nodes.new("ShaderNodeBsdfGlossy")
_gl.inputs["Color"].default_value = (0.90, 0.96, 1.0, 1)
nt.links.new(_mrc(_ruf, 0.012, 0.11), _gl.inputs["Roughness"])
nt.links.new(_nrm, _gl.inputs["Normal"])
_fr = nt.nodes.new("ShaderNodeFresnel")
_fr.inputs["IOR"].default_value = 1.33
nt.links.new(_nrm, _fr.inputs["Normal"])
_REFL = (float(arg("--refl0", 0.21)), float(arg("--refl1", 0.75)))
_refl = _mrc(_fr.outputs["Fac"], _REFL[0], _REFL[1], 0.02, 0.30)
_surf = nt.nodes.new("ShaderNodeMixShader")
nt.links.new(_refl, _surf.inputs[0]); nt.links.new(_body.outputs[0], _surf.inputs[1]); nt.links.new(_gl.outputs[0], _surf.inputs[2])
# 光斑：细碎闪点，只在吹皱的区域出现，沿太阳方位（东北偏东）渐强
_g0 = noise(nt, 3.6, 1.0, distortion=0.4)
_glv = noise(nt, 1.1, 1.0)
_glf = _math('MULTIPLY', _mrc(_g0.outputs["Fac"], 0.0, 1.0, 0.70, 0.80), map_range(nt, _glv.outputs["Fac"], 0.0, 1.2))
_pos = nt.nodes.new("ShaderNodeSeparateXYZ")
nt.links.new(texcoord(nt).outputs["Object"], _pos.inputs["Vector"])
_proj = _math('ADD', _math('MULTIPLY', _pos.outputs["X"], 0.88), _math('MULTIPLY', _pos.outputs["Y"], 0.47))
_dirf = _mrc(_proj, 0.0, 1.0, 0.0, 62.0)
_glit = _mrc(_math('MULTIPLY', _math('MULTIPLY', _glf, _dirf), _mrc(_ruf, 0.0, 1.0, 0.2, 0.9)), 0.0, 3.0, 0.0, 0.6)
_em = nt.nodes.new("ShaderNodeEmission")
_em.inputs["Color"].default_value = (1.0, 0.96, 0.88, 1.0)
if "--noglitter" not in argv:
    nt.links.new(_glit, _em.inputs["Strength"])
else:
    _em.inputs["Strength"].default_value = 0.0
if "--shorediag" in argv:
    nt.links.new(_sa.outputs["Color"], _em.inputs["Color"]); _em.inputs["Strength"].default_value = 1.0
_add = nt.nodes.new("ShaderNodeAddShader")
nt.links.new(_surf.outputs[0], _add.inputs[0]); nt.links.new(_em.outputs[0], _add.inputs[1])
# 近岸水浅：略透出湖床；阴影光线按透明处理（湖床才有光照）
_tr = nt.nodes.new("ShaderNodeBsdfTransparent")
_tr.inputs["Color"].default_value = (0.80, 0.90, 0.84, 1)
_shal = nt.nodes.new("ShaderNodeMixShader")
nt.links.new(_mrc(_sh, 0.0, 0.55, 0.45, 1.0), _shal.inputs[0])
nt.links.new(_add.outputs[0], _shal.inputs[1]); nt.links.new(_tr.outputs[0], _shal.inputs[2])
_lp = nt.nodes.new("ShaderNodeLightPath")
_mix = nt.nodes.new("ShaderNodeMixShader")
nt.links.new(_lp.outputs["Is Shadow Ray"], _mix.inputs[0])
nt.links.new(_shal.outputs[0], _mix.inputs[1]); nt.links.new(_tr.outputs[0], _mix.inputs[2])
nt.links.new(_mix.outputs[0], _out.inputs["Surface"])

# 地形切面：Rock051 层状岩 + 高度分层染色 + 裂缝
EARTH = principled("EarthCut", (0.40, 0.29, 0.19), rough=0.95, bevel=0)
nt = EARTH.node_tree
_p = nt.nodes["Principled BSDF"]
# 切面的纹理（和黄鹤楼同样的改法）：岩石贴图 0.14 → 0.26（原来一张贴图铺七个单位，石纹被放大成糊的色块）；
# 分层的波纹扭曲 4.0 → 0.8、层厚减半：原来扭曲太大，在切面的每个折面上都成了人字形的折线，像编织物，不像沉积层
_CUT = [float(v) for v in str(arg("--cut", "0.26,0.8,0.8")).split(",")]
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
# 背光的切面几乎是纯黑的：沙盘悬在浅色的背景上，朝下、背光的面本该被背景映亮，但背景板对漫反射不可见（否则整个场景被它照平）。
# 这里让切面按自己的颜色发一点光，补上那份反光
_CUTGLOW = float(arg("--cutglow", 0.16))
if _CUTGLOW > 0:
    nt.links.new(_p.inputs["Base Color"].links[0].from_socket, _p.inputs["Emission Color"])
    _p.inputs["Emission Strength"].default_value = _CUTGLOW
# 远景空气透视：按视距把表面向雾色混合（只对相机光线生效，比体积雾便宜得多）
def add_fog(mat, near=250.0, far=480.0, maxf=0.12, color=(0.84, 0.92, 0.96)):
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

def poly_roof(b, cx, cy, z, r, h, n, mat=DARK_TILE, curl=0.16, finial=True):
    """n 角攒尖顶：檐角翘起，中间下垂，顶上宝顶。"""
    pts = []
    for i in range(n):
        a0 = 2 * math.pi * i / n
        a1 = 2 * math.pi * (i + 0.5) / n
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

LC = (2.0, -4.0)   # 湖心（只用来定“朝湖心”的方向）
# 湖岸控制点（逆时针，自东岸湖滨起）。岸线 = 过这些点的闭合样条 + 一层小尺度噪波；不再是“超椭圆 + 三面拉直”的圆角方形。
# 凡是贴岸的东西（地形、驳岸、环湖路、垂柳、码头、水面的 shore 属性）都从这条线和它的距离场推出来。
SHORE_CTRL = [
    (55.5, -6.0), (55.9, 4.0), (56.0, 13.0), (55.3, 21.0), (52.4, 28.5), (48.4, 35.0), (44.4, 41.5), (41.0, 47.5), (38.0, 52.0),   # 湖滨：一公园到六公园是直的，六公园拐角后斜向断桥
    (35.6, 55.6),                                                                                                    # 断桥（白堤东端）
    (32.5, 59.0), (27.0, 62.0), (18.0, 63.6), (8.0, 62.6), (-2.0, 60.4), (-12.0, 60.8), (-21.0, 59.4),               # 北里湖北岸（北山路）
    (-26.5, 57.6), (-29.9, 56.9), (-36.2, 55.9),                                                                     # 西泠桥北堍、苏堤北端
    (-42.0, 57.2), (-47.5, 55.6), (-52.0, 51.5), (-53.2, 45.0),                                                      # 岳湖
    (-51.6, 39.5), (-48.6, 33.0),                                                                                    # 曲院风荷岬
    (-51.8, 28.6), (-57.0, 26.6), (-61.3, 23.0), (-62.6, 17.0), (-60.8, 11.0), (-57.3, 6.0), (-54.0, 1.0),           # 茅家埠（大湾）。湾底不要再往西：切进西山山体会削出一面七十度的陡崖
    (-50.0, -5.5), (-48.0, -12.0), (-49.2, -18.5), (-53.0, -23.0),                                                   # 丁家山岬
    (-58.0, -26.0), (-62.5, -29.5), (-60.0, -34.0), (-55.0, -37.0),                                                  # 浴鹄湾（小湾）
    (-52.5, -43.0), (-49.0, -50.0), (-43.8, -56.0),                                                                  # 花港
    (-37.3, -60.6),                                                                                                  # 苏堤南端
    (-31.5, -63.4), (-25.0, -63.2),                                                                                  # 小南湖
    (-19.5, -59.8), (-16.0, -55.6), (-11.5, -54.4), (-7.5, -57.4),                                                   # 南岸的岬（伸进湖里六个单位，岬头一座亭）
    (-4.0, -61.4), (3.0, -63.6), (10.0, -63.2), (15.5, -60.6),                                                       # 净慈寺前的湾
    (20.0, -56.2), (25.5, -52.6), (31.0, -53.0), (35.0, -56.2),                                                      # 夕照山岬（雷峰塔）
    (36.9, -59.6), (38.2, -63.4), (39.3, -66.6), (41.6, -66.9), (42.7, -63.0), (43.5, -59.0),                        # 长桥下的小港汊
    (43.9, -53.5), (44.4, -48.0), (45.2, -43.5), (46.2, -39.6),                                                      # 柳浪闻莺：略向湖里鼓出的岬
    (49.5, -36.5), (53.0, -33.6), (55.6, -29.5), (56.6, -24.0), (56.2, -18.5), (55.0, -14.5), (54.5, -10.5)]         # 涌金门一带的浅湾

def _shore_polygon(step=0.3):
    """闭合的向心 Catmull-Rom 样条 → 按弧长 0.3 重采样 → 沿法线加小起伏（湖滨是人工岸，压到三成）。返回逆时针点列。"""
    n = len(SHORE_CTRL)
    dense = []
    for i in range(n):
        p0, p1, p2, p3 = (SHORE_CTRL[(i + k - 1) % n] for k in range(4))
        t0 = 0.0
        t1 = t0 + math.hypot(p1[0] - p0[0], p1[1] - p0[1]) ** 0.5
        t2 = t1 + math.hypot(p2[0] - p1[0], p2[1] - p1[1]) ** 0.5
        t3 = t2 + math.hypot(p3[0] - p2[0], p3[1] - p2[1]) ** 0.5
        for q in range(24):
            t = t1 + (t2 - t1) * q / 24
            pt = []
            for c in (0, 1):
                a1 = (t1 - t) / (t1 - t0) * p0[c] + (t - t0) / (t1 - t0) * p1[c]
                a2 = (t2 - t) / (t2 - t1) * p1[c] + (t - t1) / (t2 - t1) * p2[c]
                a3 = (t3 - t) / (t3 - t2) * p2[c] + (t - t2) / (t3 - t2) * p3[c]
                b1 = (t2 - t) / (t2 - t0) * a1 + (t - t0) / (t2 - t0) * a2
                b2 = (t3 - t) / (t3 - t1) * a2 + (t - t1) / (t3 - t1) * a3
                pt.append((t2 - t) / (t2 - t1) * b1 + (t - t1) / (t2 - t1) * b2)
            dense.append((pt[0], pt[1]))
    def resample(pts):
        m = len(pts)
        seg = [math.hypot(pts[(i + 1) % m][0] - pts[i][0], pts[(i + 1) % m][1] - pts[i][1]) for i in range(m)]
        total = sum(seg)
        cnt = int(round(total / step))
        out, i, acc = [], 0, 0.0
        for k in range(cnt):
            s = total * k / cnt
            while acc + seg[i] < s:
                acc += seg[i]; i += 1
            t = (s - acc) / seg[i]
            a, b2 = pts[i], pts[(i + 1) % m]
            out.append((a[0] + (b2[0] - a[0]) * t, a[1] + (b2[1] - a[1]) * t))
        return out
    pts = resample(dense)
    m = len(pts)
    out = []
    for i in range(m):
        (xa, ya), (xb, yb) = pts[i - 1], pts[(i + 1) % m]
        L = math.hypot(xb - xa, yb - ya)
        nx, ny = (yb - ya) / L, -(xb - xa) / L           # 逆时针点列的外法线（指向岸上）
        x, y = pts[i]
        east = smooth01((x - 44.0) / 8.0)
        w = 2.0 * (fbm(x * 0.13 + 3.1, y * 0.13 + 5.7, 3) - 0.5) * (1.0 - 0.7 * east)
        out.append((x + nx * w, y + ny * w))
    return resample(out)

SHORE = _shore_polygon()                                   # [(x, y)]，逆时针，点距约 0.3
def _shore_normals():
    m, out = len(SHORE), []
    for i in range(m):
        (xa, ya), (xb, yb) = SHORE[i - 2], SHORE[(i + 2) % m]
        L = math.hypot(xb - xa, yb - ya)
        out.append(((yb - ya) / L, -(xb - xa) / L))
    return out
SHORE_N = _shore_normals()                                 # 外法线（指向岸上）

def shore_walk(step, jitter=0.0):
    """沿岸线按弧长 step 取点：(x, y, nx, ny)，n 指向岸上；切线方向 = (-ny, nx)（逆时针前进）。"""
    m, k, out = len(SHORE), 0.0, []
    while k < m:
        i = int(k) % m
        out.append((SHORE[i][0], SHORE[i][1], SHORE_N[i][0], SHORE_N[i][1]))
        k += step / 0.3 * (1.0 + (random.uniform(-jitter, jitter) if jitter else 0.0))
    return out

def shore_near(x, y):
    """离 (x, y) 最近的岸线点：(sx, sy, nx, ny)。"""
    i = min(range(len(SHORE)), key=lambda q: (SHORE[q][0] - x) ** 2 + (SHORE[q][1] - y) ** 2)
    return SHORE[i][0], SHORE[i][1], SHORE_N[i][0], SHORE_N[i][1]

# 到岸线的有符号距离场（0.5 单位网格，双线性取值）：湖内为正。港汊、岬角两侧都是真实距离，
# 岸线过渡带、浅水带和“离岸多远才能盖房种树”的判断因此处处等宽。
_SDF_X0, _SDF_Y0, _SDF_S = -100.0, -88.0, 0.5
def _lake_sdf():
    import numpy as np
    t0 = time.time()
    P = np.array(SHORE, dtype=np.float32)
    Q = np.roll(P, -1, axis=0)
    ax, ay = P[:, 0][None, :], P[:, 1][None, :]
    by = Q[:, 1][None, :]
    vx, vy = Q[:, 0][None, :] - ax, by - ay
    L2 = vx * vx + vy * vy
    vy_safe = np.where(np.abs(vy) < 1e-12, 1e-12, vy)
    gx = (_SDF_X0 + _SDF_S * np.arange(int(180 / _SDF_S) + 1)).astype(np.float32)
    gy = (_SDF_Y0 + _SDF_S * np.arange(int(174 / _SDF_S) + 1)).astype(np.float32)
    px = gx[:, None]
    rows = []
    for py in gy:
        t = np.clip(((px - ax) * vx + (py - ay) * vy) / L2, 0.0, 1.0)
        d = np.sqrt(((px - ax - vx * t) ** 2 + (py - ay - vy * t) ** 2).min(axis=1))
        cross = ((ay > py) != (by > py)) & (px < ax + vx * (py - ay) / vy_safe)
        inside = (cross.sum(axis=1) % 2) == 1
        rows.append(np.where(inside, d, -d).tolist())
    print(f"[wl] shore polygon {len(SHORE)} pts, sdf {len(gx)}x{len(gy)} in {time.time() - t0:.1f}s")
    return rows, len(gx), len(gy)
_SDF, _SDF_NX, _SDF_NY = _lake_sdf()

def lake_depth(x, y):
    """>0 在湖内（到岸线的距离），<0 在岸上。"""
    fx, fy = (x - _SDF_X0) / _SDF_S, (y - _SDF_Y0) / _SDF_S
    if fx < 0 or fy < 0 or fx >= _SDF_NX - 1 or fy >= _SDF_NY - 1:
        return -40.0
    i, j = int(fx), int(fy)
    u, v = fx - i, fy - j
    r0, r1 = _SDF[j], _SDF[j + 1]
    return (r0[i] * (1 - u) + r0[i + 1] * u) * (1 - v) + (r1[i] * (1 - u) + r1[i + 1] * u) * v

# 山体：(cx, cy, H, rx, ry)
# 山体：(cx, cy, H, rx, ry, rot)，旋转椭圆叠成连绵山脊
HILLS = [(-79, 6, 19, 19, 40, 0.15), (-70, -46, 15, 22, 15, 0.5), (-68, 50, 15, 20, 14, -0.4),
         (-86, -68, 11, 20, 16, 0.0), (-84, 70, 12, 22, 15, 0.0), (-61, -17, 7.5, 11, 12.5, 0.3),
         (-65, 36, 6, 9, 7, 0.0), (-90, 28, 16, 14, 30, 0.0),
         (27.5, -61.5, 5.5, 9.5, 8.0, 0.0), (-8, -80, 13, 34, 12, 0.1), (-46, -74, 10, 22, 12, 0.3), (50, -78, 8, 18, 10, 0.0),
         (16, 74, 7, 15, 6, 0.0), (-14, 78, 9, 24, 8, 0.0), (-44, 79, 12, 24, 11, 0.2), (42, 79, 6, 16, 8, 0.0)]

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

def island_z(x, y):
    """湖中岛屿：孤山、小瀛洲（三潭印月）、湖心亭、阮公墩。"""
    e = ((x + 19) / 15.5) ** 2 + ((y - 46) / 6.3) ** 2
    if e < 1:
        return 0.34 + 3.4 * max(0.0, 1 - e * 1.15) ** 1.3 * (0.8 + 0.4 * fbm(x * 0.3, y * 0.3, 3)), 'land'
    if ((x + 0.5) / 6.5) ** 2 + ((y - 43.4) / 3.8) ** 2 < 1:      # 孤山东南角的滩地：楼外楼、文澜阁、平湖秋月原来立在水里
        return 0.34 + 0.04 * fbm(x, y, 2), 'land'
    dx, dy = x + 10, y + 24
    r = math.hypot(dx, dy)
    if r < 10.8:
        if r > 8.9 or abs(dx) < 0.9 or abs(dy) < 0.9:
            return 0.33 + 0.05 * fbm(x, y, 2), 'land'
        return -0.45, 'water'
    if math.hypot(x - 6, y + 2) < 2.7:
        return 0.36, 'land'
    if math.hypot(x + 6, y - 12) < 2.4:
        return 0.36, 'land'
    return None

def terrain(x, y):
    d = lake_depth(x, y)
    if d > -2:
        isl = island_z(x, y)
        if isl is not None:
            return isl
    bed = -0.12 - 1.4 * smooth01(d / 7.0) + 0.15 * (fbm(x * 0.15, y * 0.15, 3) - 0.5)
    land = 0.30 + 0.22 * fbm(x * 0.08 + 1, y * 0.08 + 5, 3) * smooth01(-d / 5.0)
    land += hill_h(x, y) * smooth01(-d / 9.0)   # 山脚到岸边放缓（原来 4）：湾底切进山脚时不再是一面寸草不生的陡崖
    if d > 1.0:
        return bed, 'water'
    if d < -1.0:
        return land, 'land'
    t = smooth01((d + 1.0) / 2.0)   # 岸线过渡
    return land * (1 - t) + (-0.12) * t, ('water' if d > 0.3 else 'land')

def ground(x, y):
    return terrain(x, y)[0]

# 台地：建在坡上的殿、亭、院落，脚下的地形削平成一块台地（只改地形网格，terrain() / ground() 不动）。
# 原来建筑的高度取四角里最高的地面，台基只往下埋半个单位：坡上的殿低的一侧悬空，净慈寺的院子前半截悬在八个单位高的空中。
# 种树、修路的判断都用 ground()，判断不变、随机数的消耗就不变；只有摆放的高度用 surface()。
PADS = []          # (x0, y0, x1, y1, z)
PAD_BLEND = 1.4    # 台地边缘到原地形的过渡宽度
SITE_Z = {}        # 各处建筑的台地高度（plan_sites() 填）
def pad_site(key, cx, cy, hx, hy, frac=0.45, margin=0.35, zmin=0.34):
    """在 (cx, cy) ± (hx, hy) 上定一块台地：高度取四角和中心地面的低处往上 frac（半挖半填）。坡度很小的地方不做台地。"""
    gs = [max(zmin, ground(cx + sx * hx, cy + sy * hy)) for sx in (-1, 0, 1) for sy in (-1, 0, 1)]
    lo, hi = min(gs), max(gs)
    if hi - lo < 0.25:
        SITE_Z[key] = None
        return None
    z = lo + frac * (hi - lo)
    PADS.append((cx - hx - margin, cy - hy - margin, cx + hx + margin, cy + hy + margin, z))
    SITE_Z[key] = z
    return z
def terrain_geo(x, y):
    """地形网格实际用的高度：terrain() 加上台地。"""
    z, k = terrain(x, y)
    for (x0, y0, x1, y1, zp) in PADS:
        dd = math.hypot(max(x0 - x, 0.0, x - x1), max(y0 - y, 0.0, y - y1))
        if dd < PAD_BLEND:
            t = smooth01(1.0 - dd / PAD_BLEND)
            z = z + (zp - z) * t
            if t > 0.5:
                k = 'land'
    return z, k
def surface(x, y):
    return terrain_geo(x, y)[0]

# ----------------------------------------------------------------------------- 岛屿地形 + 切面 + 湖水
ISL = (-98.0, -86.0, 86.0, 84.0)
E_SUP = 0.6
def isl_rho(x, y):
    x0, y0, x1, y1 = ISL
    cx, cy, hw, hd = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2, (y1 - y0) / 2
    return ((abs(x - cx) / hw) ** (2 / E_SUP) + (abs(y - cy) / hd) ** (2 / E_SUP)) ** (E_SUP / 2), cx, cy

def island():
    t0 = time.time()
    b = B("Island")
    x0, y0, x1, y1 = ISL
    step = 0.75 if WEB else 0.5          # 网页版地形放粗一档（面数约减半，下载更快）
    nx, ny = int(math.ceil((x1 - x0) / step)) + 1, int(math.ceil((y1 - y0) / step)) + 1
    sx, sy = (x1 - x0) / (nx - 1), (y1 - y0) / (ny - 1)
    verts, kinds, inside = [], [], []
    for j in range(ny):
        for i in range(nx):
            x, y = x0 + i * sx, y0 + j * sy
            rho, cx, cy = isl_rho(x, y)
            ins = rho <= 1.0
            if not ins:
                x, y = cx + (x - cx) / rho, cy + (y - cy) / rho
            z, k = terrain_geo(x, y)
            verts.append((x, y, z)); kinds.append(k); inside.append(ins)
    faces, mats = [], []
    for j in range(ny - 1):
        for i in range(nx - 1):
            a = j * nx + i; bq = a + 1; c = a + nx + 1; d = a + nx
            if not (inside[a] or inside[bq] or inside[c] or inside[d]):
                continue
            faces.append((a, bq, c, d))
            mats.append(LAKEBED if any(kinds[q] == 'water' for q in (a, bq, c, d)) else TERRAIN)
    off = len(b.v)
    b.v.extend(verts)
    for f, m in zip(faces, mats):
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
    rings = [top, ring(1.0, -2.5, 0.03, 0.012, 0.4), ring(0.995, -6.0, 0.05, 0.02, 0.7), ring(0.985, -10.5, 0.065, 0.025, 0.8),
             ring(0.965, -15.0, 0.075, 0.03, 0.8), ring(0.93, -19.5, 0.085, 0.03, 0.8), ring(0.87, -23.5, 0.095, 0.03, 0.8),
             ring(0.76, -27.0, 0.1, 0.03, 0.6), ring(0.55, -30.0, 0.1, 0.03, 0.4), ring(0.3, -32.0, 0.1, 0.02, 0.3)]
    v, f = [], []
    for r in rings:
        v.extend(r)
    R = len(rings)
    for k in range(R - 1):
        for i in range(N):
            j = (i + 1) % N
            f.append((k * N + i, k * N + j, (k + 1) * N + j, (k + 1) * N + i))
    v.append((cx, cy, -33.0)); apex = len(v) - 1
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
    print(f"[wl] island grid {nx}x{ny}, faces={len(faces)} in {time.time() - t0:.1f}s")

SHORE_LINES = []   # (pts, half_width) 堤岸多段线（苏堤、白堤、西泠桥引堤），用于水面岸线距离
def seg_dist(x, y, pts):
    best = 1e9
    for i in range(len(pts) - 1):
        (ax, ay), (bx, by) = pts[i], pts[i + 1]
        vx, vy = bx - ax, by - ay
        tt = max(0.0, min(1.0, ((x - ax) * vx + (y - ay) * vy) / (vx * vx + vy * vy)))
        best = min(best, math.hypot(x - ax - vx * tt, y - ay - vy * tt))
    return best

def shore_dist(x, y):
    """水面上某点到最近岸线的距离（外岸、孤山、小瀛洲、湖心亭、阮公墩、堤岸）。"""
    d = lake_depth(x, y)
    e = ((x + 19) / 15.5) ** 2 + ((y - 46) / 6.3) ** 2
    d = min(d, (math.sqrt(e) - 1.0) * 9.0)
    d = min(d, (math.sqrt(((x + 0.5) / 6.5) ** 2 + ((y - 43.4) / 3.8) ** 2) - 1.0) * 4.8)
    r = math.hypot(x + 10, y + 24)
    d = min(d, r - 10.8 if r > 9.85 else 8.9 - r)
    d = min(d, math.hypot(x - 6, y + 2) - 2.7, math.hypot(x + 6, y - 12) - 2.4)
    for (pts, hw) in SHORE_LINES:
        d = min(d, seg_dist(x, y, pts) - hw)
    return d

def lake_water():
    """湖水网格（1 单位），顶点属性 shore：0 开阔水面 → 1 岸线，材质用它做浅水带与白沫。"""
    t0 = time.time()
    w = B("Water")
    x0, y0, x1, y1, step = -72, -74, 62, 70, 1.0
    nx, ny = int((x1 - x0) / step) + 1, int((y1 - y0) / step) + 1
    grid = [[(x0 + i * step, y0 + j * step) for i in range(nx)] for j in range(ny)]
    wet = [[lake_depth(x, y) > -1.6 for (x, y) in row] for row in grid]
    # 只保留湖内和岸边一圈的格子：原来是一整块矩形，东南角伸出了岛缘，在崖壁上露出一小片淡蓝色
    idx, verts, sh, faces = {}, [], [], []
    def vid(i, j):
        if (i, j) not in idx:
            x, y = grid[j][i]
            idx[(i, j)] = len(verts)
            verts.append((x, y, 0.0))
            sd = shore_dist(x, y)
            sh.append((1.0 - smooth01(sd / 2.6), smooth01(sd / 14.0)))
        return idx[(i, j)]
    for j in range(ny - 1):
        for i in range(nx - 1):
            if wet[j][i] or wet[j][i + 1] or wet[j + 1][i] or wet[j + 1][i + 1]:
                faces.append((vid(i, j), vid(i + 1, j), vid(i + 1, j + 1), vid(i, j + 1)))
    w.add(verts, faces, WATER)
    ob = w.build()
    attr = ob.data.color_attributes.new(name="shore", type='FLOAT_COLOR', domain='POINT')
    for k, (s, dp) in enumerate(sh):
        attr.data[k].color = (s, dp, 0.0, 1.0)
    print(f"[wl] lake water grid {nx}x{ny} in {time.time() - t0:.1f}s")
# ----------------------------------------------------------------------------- 植被（实例化）
KEEP = []   # (x, y, r) 禁止种树的区域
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
TINTS = {"peach": ((0.96, 0.62, 0.72), 0.7), "maple": ((0.60, 0.23, 0.09), 0.62), "ginkgo": ((0.82, 0.63, 0.18), 0.66)}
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
        col = mix_rgb(nt, col, rgb(nt, (0.24, 0.42, 0.27)), 0.65, 'MIX')
    elif 'tree_small' in mat.name:
        col = mix_rgb(nt, col, rgb(nt, (0.44, 0.62, 0.22)), 0.55, 'MIX')
    else:
        col = mix_rgb(nt, col, rgb(nt, (0.36, 0.48, 0.22)), 0.55, 'MIX')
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
    print("[wl] tree library:", {k: [(round(h, 2)) for (_, h, _) in v] for k, v in VARIANTS.items()})

N_PLANTS = 0
def plant(kind, x, y, s=1.0, z=None):
    global N_PLANTS
    if isl_rho(x, y)[0] > 0.975:   # 岛缘之外不种树（避免悬空）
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

PLANT_REG = []   # 已种的树 (x, y, 物体或 PLANTS 下标)
CLEAR = []       # 挪了位置的建筑的新占地 (x0, y0, x1, y1)：种完树以后把压在下面的树拿掉
def clear_plants():
    """建筑挪了位置，避让范围却仍登记在原处（见 _keepz），新位置上可能已经种了树：全部种完以后拿掉。"""
    global N_PLANTS
    n = 0
    for i, (x, y, o) in enumerate(PLANT_REG):
        if o is None or not any(x0 < x < x1 and y0 < y < y1 for (x0, y0, x1, y1) in CLEAR):
            continue
        if WEB:
            PLANTS[o] = None
        else:
            bpy.data.objects.remove(o, do_unlink=True)
        PLANT_REG[i] = (x, y, None)
        n += 1; N_PLANTS -= 1
    print(f"[wl] plants removed under moved buildings: {n}")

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
    SHORE_LINES.append((pts, width / 2))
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
    return max(surface(cx + sx * w / 2, cy + sy * d / 2) for sx in (-1, 1) for sy in (-1, 1)) - 0.06

BS = 1.4   # 建筑整体放大系数（沙盘比例下让楼阁读得清）
FOOT = []  # 每座殿、亭的占地：(名字, cx, cy, 屋顶半宽, 屋顶半深, 台基半宽, 台基半深)，建完以后自检有没有互相穿插、有没有立在水里

def _keepz(kz, x, y, r):
    """殿、亭的避让范围。kz=None 照常登记；kz=(x, y, r) 登记成给定的（挪了位置、改了大小的建筑仍登记原来的范围：
    避让范围一变，种树时的判断跟着变，随机数的消耗就变，整个沙盘的树都会换位置）；kz=False 不登记。"""
    if kz is None:
        keep(x, y, r)
    elif kz:
        keep(*kz)

def hall_jn(b, cx, cy, w, d, h, roof=DARK_TILE, wall=WHITE_WALL, double=False, z0=None, plat=0.14,
            roof_h=None, stair=False, ridge=0.6, plat_mat=GRANITE, col_mat=COLUMN, kz=None, name="殿"):
    w, d, h = w * BS, d * BS, h * BS
    foot = 0.5
    if z0 is None:
        z0 = base_z(cx, cy, w + 0.6, d + 0.6)
        # 台基往下一直埋到四角里最低的地面以下（水里的埋到湖底）：原来只埋半个单位，坡上低的一侧是悬空的
        foot = max(0.5, z0 - min(surface(cx + sx * (w + 0.5) / 2, cy + sy * (d + 0.5) / 2) for sx in (-1, 1) for sy in (-1, 1)) + 0.3)
    _keepz(kz, cx, cy, max(w, d) * 0.7 + 0.5)
    z = z0
    pw, pd = w + 0.5, d + 0.5
    FOOT.append((name, cx, cy, w / 2 + 0.35 + 0.1 * h, d / 2 + 0.35 + 0.1 * h, pw / 2, pd / 2))
    box(b, cx, cy, z - foot, pw, pd, plat + foot, plat_mat)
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

def pavilion_jn(b, cx, cy, r, h, n=6, z0=None, double=False, roof=DARK_TILE, plat=0.18, phase=0.0, kz=None, name="亭"):
    r, h = r * BS, h * BS
    foot = 0.5
    if z0 is None:
        z0 = base_z(cx, cy, r * 2, r * 2)
        foot = max(0.5, z0 - min(surface(cx + sx * r, cy + sy * r) for sx in (-1, 1) for sy in (-1, 1)) + 0.3)
    _keepz(kz, cx, cy, r + 0.8)
    FOOT.append((name, cx, cy, (r + 0.55) * 0.9, (r + 0.55) * 0.9, (r + 0.4) * 0.9, (r + 0.4) * 0.9))
    prism(b, cx, cy, z0 - foot, r + 0.4, plat + foot, GRANITE, n=n, phase=phase)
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

def eave_ring(b, cx, cy, z, r_out, r_in, rise, n, mat, curl, flare, seg=6):
    """n 边形的一圈腰檐：檐口分段，越靠近檐角抬得越高、伸得越远（按三次方收在角上，中段平直），屋面自檐口到上沿略微下凹。
    原来是一个直壁的棱台（cone），檐口是直线，檐角不翘。返回檐口和上沿各个角的位置（接戗脊用）。"""
    if WEB:
        seg = 2
    m = n * seg
    def ring(r, zz, cu, fl, sag=0.0):
        pts = []
        for k in range(n):
            a0, a1 = 2 * math.pi * k / n, 2 * math.pi * (k + 1) / n
            for j in range(seg):
                t = j / seg
                s = abs(2 * t - 1) ** 3
                x = (1 - t) * math.cos(a0) + t * math.cos(a1)
                y = (1 - t) * math.sin(a0) + t * math.sin(a1)
                rr = r + fl * s
                pts.append((cx + rr * x, cy + rr * y, zz + cu * s - sag))
        return pts
    outer = ring(r_out, z, curl, flare)
    mid = ring((r_out + r_in) / 2, z + rise * 0.5, curl * 0.3, flare * 0.3, sag=0.12 * rise)
    inner = ring(r_in, z + rise, 0.0, 0.0)
    top = outer + mid + inner
    faces = []
    for i in range(m):
        j = (i + 1) % m
        faces.append((i, j, m + j, m + i))
        faces.append((m + i, m + j, 2 * m + j, 2 * m + i))
    _shell(b, top, faces, m, mat, t=0.07)
    return [outer[k * seg] for k in range(n)], [inner[k * seg] for k in range(n)]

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
        oc, ic = eave_ring(b, cx, cy, z + sh - 0.06, r + eave, r * 0.8, 0.34, 8, roof, curl=0.40 * eave, flare=0.14 * eave)
        for k in range(8):                                             # 戗脊：从翘起的檐角接到上沿
            rod(b, oc[k], ic[k], 0.03 if slim else 0.045, RIDGE, lift=0.01)
        z += sh + 0.26
        r *= shrink
    poly_roof(b, cx, cy, z - 0.02, r + eave * 0.95, r * 1.1 + 0.5, 8, roof, finial=False)
    zt = z - 0.02 + r * 1.1 + 0.5
    prism(b, cx, cy, zt - 0.1, 0.12, 1.2, FINIAL, n=6)
    for k in range(4):
        prism(b, cx, cy, zt + 0.15 + k * 0.25, 0.22 - 0.03 * k, 0.06, FINIAL, n=8)

def house(x, y, w, d, h, ang, wall=WHITE_WALL, roof=DARK_TILE, flat=False, floors=2):
    """民居：坡顶（粉墙黛瓦，偶有二层）或平顶楼房（外墙+窗带+女儿墙）。"""
    if isl_rho(x, y)[0] > 0.93:   # 岛缘之外不建房
        return
    b = B("House")
    z0 = ground(x, y) - 0.05
    box(b, 0, 0, z0 - 0.3, w + 0.2, d + 0.2, 0.3 + 0.08, GRANITE)
    if flat:
        fh = 0.55
        H = floors * fh
        if wall is WHITE_WALL:
            wall = T_WARM                               # 平顶楼不用粉墙的白：太阳一照就是一个白盒子
        box(b, 0, 0, z0 + 0.08, w, d, H, wall)
        for k in range(floors):
            box(b, 0, 0, z0 + 0.08 + k * fh + 0.16, w + 0.03, d + 0.03, 0.22, WIN_GLASS)
        _face_cols(b, 0, 0, w, d, wall, 0.55, 0.18, 0.03, z0 + 0.08, z0 + 0.08 + H, True)   # 窗间墙：把窗带分成一格格的窗
        box(b, 0, 0, z0 + 0.08 + H, w + 0.08, d + 0.08, 0.06, FLAT_ROOF)
        for (sx, sy, ww, dd) in ((0, -1, w + 0.08, 0.06), (0, 1, w + 0.08, 0.06), (-1, 0, 0.06, d + 0.08), (1, 0, 0.06, d + 0.08)):
            box(b, sx * (w / 2 + 0.01), sy * (d / 2 + 0.01), z0 + 0.14 + H, ww, dd, 0.05, CONCRETE)   # 女儿墙
        if random.random() < 0.6:
            box(b, w * 0.2, d * 0.1, z0 + 0.14 + H, w * 0.3, d * 0.35, 0.25, CONCRETE)
        if random.random() < 0.5:
            box(b, -w * 0.25, -d * 0.15, z0 + 0.14 + H, 0.18, 0.18, 0.2, KERB)                    # 水箱
    else:
        box(b, 0, 0, z0 + 0.08, w, d, h, wall)
        box(b, 0, -d / 2 + 0.005, z0 + 0.2, w * 0.7, 0.03, min(h, 1.0) * 0.6, LATTICE)
        if h > 1.3:   # 二层：腰檐
            box(b, 0, 0, z0 + 0.08 + h * 0.5, w + 0.3, d + 0.3, 0.05, roof)
        hip_roof(b, 0, 0, z0 + 0.08 + h, w + 0.5, d + 0.5, 0.36 * d + 0.15, roof, ridge=random.uniform(0.55, 0.8), curl=0.1)
    b.build(loc=(x, y, 0), rot=ang)
    keep(x, y, max(w, d) * 0.7)

def _compound_old_keeps(cx, cy, w, d, nh):
    """原来的 compound() 登记的避让范围（照原样登记，种树的判断才不变）。"""
    keep(cx, cy, max(w, d) * 0.72)
    kh = lambda x, y, ww, dd: keep(x, y, max(ww * BS, dd * BS) * 0.7 + 0.5)
    kh(cx, cy - d / 2, min(2.4, w * 0.4), 1.2)
    for i in range(nh):
        kh(cx, cy - d / 2 + d * (i + 0.5) / nh + 0.3, min(w - 1.6, 2.6 + 1.0 * i), 1.6 + 0.3 * i)
    for sx in (-1, 1):
        kh(cx + sx * (w / 2 - 1.1), cy, 1.4, min(d * 0.45, 5.0))

def compound(b, cx, cy, w, d, wall_mat, halls, face=-1, roof=DARK_TILE, z0=None, side=None, tag="院"):
    """院落：一圈围墙，门殿骑在正面的墙上，殿沿中轴线自前往后排。
    halls = [(宽, 深, 高, 是否重檐), ...]，是成品尺寸（不再乘 BS）；face = 门朝哪边（-1 朝南，+1 朝北）；
    side = (宽, 深, 高)：最后一座殿（正殿）两侧各一座配殿，三座并排。
    原来的写法是把三座殿按院深三等分硬摆进去，建筑整体放大 1.4 倍以后院子没跟着放大：
    殿与殿、殿与配殿的屋檐互相切进去（自检出过 26 处）。现在按屋檐的实际进深排，排不下就报错。
    这里的殿都不登记避让范围（调用的地方用 _compound_old_keeps 登记原来的）。"""
    if z0 is None:
        z0 = base_z(cx, cy, w, d)
    zlo = min(surface(cx + sx * (w / 2 + 0.2), cy + sy * (d / 2 + 0.2)) for sx in (-1, 0, 1) for sy in (-1, 0, 1))
    box(b, cx, cy, min(zlo, z0) - 0.4, w + 0.5, d + 0.5, z0 - min(zlo, z0) + 0.4 - 0.02, GRANITE)       # 院子的石台（坡上的一侧是一道挡墙）
    for (x0, y0, x1, y1) in ((cx - w / 2, cy - d / 2, cx + w / 2, cy - d / 2), (cx - w / 2, cy + d / 2, cx + w / 2, cy + d / 2),
                             (cx - w / 2, cy - d / 2, cx - w / 2, cy + d / 2), (cx + w / 2, cy - d / 2, cx + w / 2, cy + d / 2)):
        # 东西向的两道墙通长，南北向的两道夹在中间：四角不再有两道墙重叠、面共面（渲染出来是黑块）
        horiz = x0 != x1
        ww = abs(x1 - x0) + 0.3 if horiz else 0.3
        dd = 0.3 if horiz else abs(y1 - y0) - 0.3
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, z0 - 0.3, ww, dd, 0.3 + 0.7, wall_mat)
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, z0 + 0.7, ww + 0.14, dd + (0.14 if horiz else -0.14), 0.1, DARK_TILE)
    def H(x, y, W, D, Hh, double=False, stair=False, plat=0.14, nm="殿"):
        hall_jn(b, x, y, W / BS, D / BS, Hh / BS, roof=roof, wall=wall_mat, z0=z0, double=double, stair=stair, plat=plat, kz=False, name=tag + nm)
    over = lambda Hh: 0.35 + 0.1 * Hh
    H(cx, cy + face * d / 2, min(3.0, 0.3 * w), 1.2, 1.0, plat=0.1, nm="门")
    cur = 0.6 + over(1.0)                                         # 门殿屋檐伸进院里多少
    R = [D + 2 * over(Hh) for (W, D, Hh, dbl) in halls]
    gap = (d - cur - 0.25 - sum(R)) / len(halls)
    assert gap >= 0.3, f"{tag}: 院深 {d} 排不下这几座殿（每进院子只剩 {gap:.2f}）"
    for i, (W, D, Hh, dbl) in enumerate(halls):
        assert W / 2 + over(Hh) <= w / 2 - 0.2, f"{tag}: 第 {i + 1} 座殿比院子宽"
        cur += gap
        y = cy + face * (d / 2 - cur - R[i] / 2)
        H(cx, y, W, D, Hh, double=dbl, stair=(face < 0), nm=f"{i + 1}")
        if side and i == len(halls) - 1:
            sw, sd, sh = side
            sx_ = W / 2 + over(Hh) + 0.3 + sw / 2 + over(sh)
            assert sx_ + sw / 2 + over(sh) <= w / 2 - 0.12, f"{tag}: 配殿排不下"
            for sg in (-1, 1):
                H(cx + sg * sx_, y - face * 0.1, sw, sd, sh, plat=0.1, nm="配")
        cur += R[i]
    CLEAR.append((cx - w / 2 - 0.9, cy - d / 2 - 0.9, cx + w / 2 + 0.9, cy + d / 2 + 0.9))
    return z0

def stone_lantern(b, x, y):
    """三潭印月的石塔。"""
    prism(b, x, y, -0.6, 0.38, 0.9, GRANITE, n=8)
    v, f = icosphere(x, y, 0.75, 0.42, sub=1, squash=1.0, jit=0.0)
    b.add(v, f, GRANITE)
    cone(b, x, y, 1.1, 0.5, 0.1, 0.4, GRANITE, n=8, uv=False)
    prism(b, x, y, 1.45, 0.06, 0.3, GRANITE, n=6)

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
            for sg in (-1, 1):
                if along_x:
                    box(b, cx + u, cy + sg * d / 2, zb, width, 2 * out, zt - zb, mat)
                else:
                    box(b, cx + sg * w / 2, cy + u, zb, 2 * out, width, zt - zb, mat)

def _tower_roof(b, cx, cy, zt, w, d, rim, rs, n_box):
    """平屋顶：屋面、四周女儿墙（四段对接，不在墙角重叠）、几个高矮不一的设备间。"""
    box(b, cx, cy, zt, w + 0.04, d + 0.04, 0.05, T_ROOF)
    t_, h_ = 0.07, 0.15
    for sg in (-1, 1):
        box(b, cx, cy + sg * (d / 2 + 0.04 - t_ / 2), zt, w + 0.08, t_, h_, rim)
        box(b, cx + sg * (w / 2 + 0.04 - t_ / 2), cy, zt, t_, d + 0.08 - 2 * t_, h_, rim)
    for j in range(n_box):
        mw, md = rs.uniform(0.4, min(1.0, w * 0.32)), rs.uniform(0.35, min(0.8, d * 0.4))
        mx = cx + rs.uniform(-1, 1) * (w / 2 - mw / 2 - 0.22)
        my = cy + rs.uniform(-1, 1) * max(0.0, d / 2 - md / 2 - 0.22)
        box(b, mx, my, zt + 0.05, mw, md, 0.22 + 0.11 * j, T_PLANT if j % 2 == 0 else T_GREY)

T_FH = 0.5   # 高楼层高
TOWER_N = {}  # 各种楼型建了几栋（日志里看分布）
def _tn(k):
    TOWER_N[k] = TOWER_N.get(k, 0) + 1

# 高楼原来三种做法都是直上直下的方盒子，四个立面一模一样。楼在成图里只有几十个像素高，读得出来的是轮廓和阴影，
# 所以改的是体量（和黄鹤楼同样的思路）。街区的随机数 rs 后面还要用来摆别的楼、绿地和行道树：
# 这几个函数里 rs 的取数次数和顺序一个不变，新加的变化都用按位置定种子的 r2，别处才不会跟着变。
def _r2(cx, cy, nf):
    return random.Random(int(round(cx * 977 + cy * 131)) * 5 + nf)

def _clad(b, cx, cy, w, d, zb, zt, fh, wall, glass, sides=(1, 1, 1, 1), pier=0.58, pw=0.2, piers=True):
    """给一个方盒体量开窗：每层一条玻璃带，只在 sides 标出的面上露出来（南 -y、东 +x、北 +y、西 -x），
    其余的面缩在墙里，是实墙（板楼的山墙）；露出的面上再排窗间墙。一层一个盒子，不因为分面多出几何。"""
    s0, s1, s2, s3 = sides
    e_, r_ = 0.016, 0.03
    x0, x1 = cx - w / 2 - (e_ if s3 else -r_), cx + w / 2 + (e_ if s1 else -r_)
    y0, y1 = cy - d / 2 - (e_ if s0 else -r_), cy + d / 2 + (e_ if s2 else -r_)
    nf = max(1, int(round((zt - zb) / fh)))
    f = (zt - zb) / nf
    for k in range(nf):
        box(b, (x0 + x1) / 2, (y0 + y1) / 2, zb + k * f + 0.26 * f, x1 - x0, y1 - y0, 0.46 * f, glass)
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

def _curtain(b, cx, cy, w, d, zb, zt, gm, frame, band, fin):
    """玻璃幕墙的一段体量：玻璃盒子，每层一道楼板线（band 是线的高度），竖梃间距 fin（0 = 不要）。"""
    box(b, cx, cy, zb, w, d, zt - zb, gm)
    nf = max(1, int(round((zt - zb) / T_FH)))
    f = (zt - zb) / nf
    for k in range(1, nf + 1):
        box(b, cx, cy, zb + k * f - band, w + 0.03, d + 0.03, band, frame)
    if fin > 0:
        _face_cols(b, cx, cy, w, d, frame, fin, 0.06, 0.03, zb, zt, True)

def tower_glass(b, cx, cy, w, d, nf, z0, rs):
    """玻璃幕墙写字楼。三种体量：玻璃楼身旁边立一个实墙的核心筒（比楼身高一截）；分三段往一个角收进；整块玻璃体加屋顶机房。
    楼板线只用铝框的颜色、不加粗到 0.1 以上：黄鹤楼试过 0.16 高的白色窗下墙，缩到成图的大小整栋楼成了白盒子。"""
    H = nf * T_FH
    zt = z0 + H
    gm = CURTAIN_B if rs.random() < 0.6 else CURTAIN_G
    frame = T_FRAME if rs.random() < 0.6 else T_GREY
    r2 = _r2(cx, cy, nf)
    st, sp, fn = r2.random(), r2.random(), r2.random()
    band = 0.10 if sp < 0.25 else 0.06
    fin = 0.0 if (sp < 0.25 and fn < 0.6) else (0.34 if fn > 0.75 else 0.62)
    def top(tx, ty, tw, td, tz):
        """屋顶：rs 的取数和原来一样（高的没有设备间、有一根天线；矮的两个设备间）。返回天线的高度。"""
        if nf >= 8:
            _tower_roof(b, tx, ty, tz, tw, td, frame, rs, 0)
            return rs.uniform(0.7, 1.3)
        _tower_roof(b, tx, ty, tz, tw, td, frame, rs, 2)
        return 0.0
    if st < 0.42 and nf >= 6:
        _tn("核心筒写字楼")
        sd, sy_ = r2.choice((-1, 1)), r2.choice((-1, 1))
        cw, cd, up = w * 0.27, d * 0.72, r2.uniform(0.45, 0.8)
        sw = w - cw + 0.06
        sx = cx - sd * (cw - 0.06) / 2
        _curtain(b, sx, cy, sw, d, z0, zt, gm, frame, band, fin)
        mast = top(sx, cy, sw, d, zt)
        kx, ky = cx + sd * (w - cw) / 2, cy + sy_ * (d - cd) / 2 * 0.6
        core = T_BRICK if gm is CURTAIN_G else T_BEIGE               # 筒体用和玻璃分得开的面材
        box(b, kx, ky, z0, cw, cd, H + up, core)
        for k in range(3, nf, 3):                                     # 每三层一道分缝线
            box(b, kx, ky, z0 + k * T_FH - 0.02, cw + 0.03, cd + 0.03, 0.03, T_FRAME)
        box(b, kx + sd * (cw / 2 - 0.02), ky, z0 + 0.45, 0.07, 0.14, H + up - 0.8, WIN_GLASS)
        box(b, kx, ky, z0 + H + up, cw + 0.06, cd + 0.06, 0.05, T_ROOF)
        if mast:
            prism(b, kx, ky, z0 + H + up + 0.05, 0.03, mast, T_FRAME, n=6)
    elif st < 0.74 and nf >= 8:
        _tn("收进写字楼")
        ax, ay = r2.choice((-1, 1)), r2.choice((-1, 1))
        z1, z2 = z0 + int(round(nf * 0.55)) * T_FH, z0 + int(round(nf * 0.82)) * T_FH
        w2, d2 = w - 0.6, d - 0.5
        w3, d3 = w2 - 0.5, d2 - 0.45
        c2 = (cx + ax * 0.3, cy + ay * 0.25)
        c3 = (c2[0] + ax * 0.25, c2[1] + ay * 0.225)
        _curtain(b, cx, cy, w, d, z0, z1, gm, frame, band, fin)
        _curtain(b, c2[0], c2[1], w2, d2, z1, z2, gm, frame, band, fin)
        _curtain(b, c3[0], c3[1], w3, d3, z2, zt, gm, frame, band, fin)
        for (tx, ty, tw, td, tz) in ((cx, cy, w, d, z1), (c2[0], c2[1], w2, d2, z2)):     # 两层露台：屋面 + 女儿墙（不动 rs）
            box(b, tx, ty, tz, tw + 0.04, td + 0.04, 0.05, T_ROOF)
            for sg in (-1, 1):
                box(b, tx, ty + sg * (td / 2 + 0.005), tz, tw + 0.08, 0.07, 0.15, frame)
                box(b, tx + sg * (tw / 2 + 0.005), ty, tz, 0.07, td - 0.06, 0.15, frame)
        mast = top(c3[0], c3[1], w3, d3, zt)
        if mast:
            prism(b, c3[0], c3[1], zt + 0.05, 0.03, mast + 0.4, T_FRAME, n=6)
    else:
        _tn("玻璃盒写字楼")
        _curtain(b, cx, cy, w, d, z0, zt, gm, frame, band, fin)
        mast = top(cx, cy, w, d, zt)
        if nf >= 8:
            box(b, cx, cy, zt + 0.05, w * 0.56, d * 0.56, 0.5, gm)
            box(b, cx, cy, zt + 0.55, w * 0.56 + 0.06, d * 0.56 + 0.06, 0.05, frame)
            prism(b, cx + w * 0.1, cy, zt + 0.6, 0.03, mast, T_FRAME, n=6)

def tower_slab(b, cx, cy, w, d, nf, z0, rs, wall):
    """住宅板楼：朝南是一列列凸出来的阳台（玻璃在里，两侧隔墙，栏板一层一条），背面是凸出屋面的楼梯间，
    两头的山墙是实墙、只有一条竖窗，檐口一道色带，屋顶有设备间、水箱和成排的太阳能热水器。"""
    _tn("住宅板楼")
    H = nf * T_FH
    zt = z0 + H
    r2 = _r2(cx, cy, nf)
    acc = r2.choice((T_BRICK, T_GREY, T_BEIGE, T_BRICK))
    if acc is wall:
        acc = T_GREY
    box(b, cx, cy, z0, w, d, H, wall)
    _clad(b, cx, cy, w, d, z0, zt, T_FH, wall, WIN_GLASS, sides=(1, 0, 1, 0))
    for sg in (-1, 1):
        box(b, cx + sg * (w / 2 - 0.02), cy + r2.uniform(-0.2, 0.2) * d, z0 + 0.4, 0.07, 0.18, H - 0.7, WIN_GLASS)
    box(b, cx, cy, zt - 0.06, w + 0.06, d + 0.06, 0.06, acc)
    nb = max(2, int(w / 1.3))
    bw_ = w / nb * 0.5
    for j in range(nb):
        x = cx - w / 2 + (j + 0.5) * w / nb
        yf = cy - d / 2
        box(b, x, yf - 0.09, z0, bw_, 0.28, H - 0.1, WIN_GLASS)
        for sg in (-1, 1):
            box(b, x + sg * bw_ / 2, yf - 0.105, z0, 0.06, 0.31, H - 0.04, acc)
        for k in range(nf):
            box(b, x, yf - 0.10, z0 + k * T_FH - 0.02, bw_ + 0.04, 0.30, T_FH * 0.42, BALCONY)
    nc = 1 if w < 3.2 else 2
    for j in range(nc):
        x = cx - w / 2 + (j + 0.5) * w / nc
        yb = cy + d / 2
        box(b, x, yb + 0.07, z0, 0.56, 0.24, H + 0.36, wall)
        box(b, x, yb + 0.175, z0 + 0.4, 0.13, 0.05, H - 0.3, WIN_GLASS)
        box(b, x, yb + 0.07, z0 + H + 0.36, 0.62, 0.30, 0.04, T_ROOF)
    _tower_roof(b, cx, cy, zt, w, d, wall, rs, 2)
    prism(b, cx + rs.uniform(-0.3, 0.3) * w, cy + d * 0.12, zt + 0.05, 0.16, 0.26, T_PLANT, n=8)   # 水箱
    if not WEB:
        m = max(2, int((w - 0.6) / 0.4))
        for i in range(m):
            box(b, cx - (m - 1) * 0.2 + i * 0.4, cy - d * 0.27, zt + 0.07, 0.26, 0.14, 0.03, WIN_GLASS)

def tower_strip(b, cx, cy, w, d, nf, z0, rs, wall):
    """塔楼：竖向窗带，楼板线横着压过去；两层高的基座；顶上两层收进，一半再戴一个四坡瓦顶（"平改坡"），另一半是十字形平面的住宅塔楼。"""
    H = nf * T_FH
    zt = z0 + H
    r2 = _r2(cx, cy, nf)
    kind = r2.random()
    if kind < 0.4:
        _tn("十字住宅")
        da, wb, up = d * 0.58, w * 0.5, T_FH * r2.choice((1, 2))
        acc = r2.choice((T_BRICK, T_GREY, wall))
        box(b, cx, cy, z0, w, da, H, wall)
        _clad(b, cx, cy, w, da, z0, zt, T_FH, wall, WIN_GLASS)
        box(b, cx, cy, z0, wb, d, H + up, acc)
        _clad(b, cx, cy, wb, d, z0, zt + up, T_FH, acc, WIN_GLASS, pier=0.46, pw=0.15)
        _tower_roof(b, cx, cy, zt, w, da, wall, rs, 0)
        box(b, cx, cy, zt + up, wb + 0.04, d + 0.04, 0.05, T_ROOF)
        for sg in (-1, 1):
            box(b, cx, cy + sg * (d / 2 + 0.005), zt + up, wb + 0.08, 0.07, 0.15, acc)
            box(b, cx + sg * (wb / 2 + 0.005), cy, zt + up, 0.07, d - 0.06, 0.15, acc)
        prism(b, cx, cy + d * 0.2, zt + up + 0.05, 0.16, 0.26, T_PLANT, n=8)
        return
    _tn("窗带塔楼")
    box(b, cx, cy, z0, w, d, H, wall)
    _face_cols(b, cx, cy, w, d, WIN_GLASS, 0.66, 0.34, 0.02, z0 + 0.35, zt - 0.15, False)
    for k in range(1, nf):
        box(b, cx, cy, z0 + k * T_FH - 0.04, w + 0.07, d + 0.07, 0.045, wall)
    box(b, cx, cy, z0, w + 0.09, d + 0.09, 2 * T_FH - 0.04, T_GREY if wall is not T_GREY else T_BEIGE)   # 两层高的基座
    box(b, cx, cy, z0 + 0.12, w + 0.11, d + 0.11, T_FH * 0.8, WIN_GLASS)
    _tower_roof(b, cx, cy, zt, w, d, wall, rs, 0)
    cw, cd, chh = w - 0.8, d - 0.8, 2 * T_FH * 0.9
    box(b, cx, cy, zt + 0.05, cw, cd, chh, wall)
    box(b, cx, cy, zt + 0.05 + 0.12, cw + 0.03, cd + 0.03, T_FH * 0.42, WIN_GLASS)
    box(b, cx, cy, zt + 0.05 + T_FH * 0.9 + 0.12, cw + 0.03, cd + 0.03, T_FH * 0.42, WIN_GLASS)
    if kind > 0.7:
        hip_roof(b, cx, cy, zt + 0.05 + chh, cw + 0.3, cd + 0.3, 0.45 + 0.1 * min(cw, cd),
                 GREY_TILE2 if r2.random() < 0.5 else DARK_TILE, ridge=0.3, curl=0.03, ridge_beam=False)
    else:
        box(b, cx, cy, zt + 0.05 + chh, cw + 0.08, cd + 0.08, 0.06, T_ROOF)
        prism(b, cx, cy, zt + 0.11 + chh, 0.028, r2.uniform(0.5, 1.1), T_FRAME, n=6)

def tower_podium(b, cx, cy, w, d, z0, glassy):
    """裙楼：两层，通长的玻璃橱窗带，平顶；屋顶一角是绿地。"""
    ph = 0.8
    box(b, cx, cy, z0, w, d, ph, T_GREY if glassy else T_WARM)
    box(b, cx, cy, z0 + 0.07, w + 0.04, d + 0.04, 0.27, WIN_GLASS)
    box(b, cx, cy, z0 + 0.47, w + 0.04, d + 0.04, 0.2, WIN_GLASS)
    box(b, cx, cy, z0 + ph, w + 0.07, d + 0.07, 0.05, T_ROOF)

def lowrise(b, cx, cy, w, d, nf, z0, rs):
    """多层楼：三到五层，窗带加窗间墙；一半是杭州常见的"平改坡"瓦顶，一半平顶。
    长的楼两头多半是实墙的山墙，一半的楼朝南挂阳台。rs 的取数和原来一样，新加的变化用 r2。"""
    wall = rs.choice((T_WARM, T_WARM, T_BEIGE, T_BRICK, FACADE2, T_GREY))
    r2 = _r2(cx, cy, nf + 17)
    fh = 0.4
    H = nf * fh
    box(b, cx, cy, z0, w, d, H, wall)
    blank = r2.random() < 0.55 and w > 1.3 * d
    balc = r2.random() < 0.5 and nf >= 4
    _clad(b, cx, cy, w, d, z0, z0 + H, fh, wall, WIN_GLASS, sides=((1, 0, 1, 0) if blank else (1, 1, 1, 1)), pier=0.56, pw=0.2)
    if blank:
        for sg in (-1, 1):
            box(b, cx + sg * (w / 2 - 0.02), cy, z0 + 0.3, 0.07, 0.16, H - 0.5, WIN_GLASS)
    if balc:
        n = 2 if w < 3.1 else 3
        bw_ = w / n * 0.46
        for j in range(n):
            u = -w / 2 + (j + 0.5) * w / n
            for k in range(nf):
                box(b, cx + u, cy - d / 2 - 0.06, z0 + k * fh - 0.01, bw_, 0.18, fh * 0.42, BALCONY)
    if rs.random() < 0.5:
        hip_roof(b, cx, cy, z0 + H, w + 0.28, d + 0.28, 0.3, GREY_TILE2 if rs.random() < 0.5 else DARK_TILE, ridge=0.78, curl=0.02, ridge_beam=False)
    else:
        _tower_roof(b, cx, cy, z0 + H, w, d, wall, rs, 1)

CITY_RECTS = []   # 现代城区各街区的范围 (cx, cy, 半宽, 半深)：街区的避让范围是一个大圆，补树时按实际的矩形算
def city(x0s, y0s, x1s, y1s, floors=(5, 9), bw=5.0, bd=9.0, street=1.8, density=0.92):
    """湖滨老城后面的现代城区（一列街区）：沥青街道 + 铺装地块，街区分三种——
    行列式住宅（两三排带阳台的板楼）、写字楼（玻璃幕墙塔楼 + 裙楼 + 多层楼）、混合（竖窗带塔楼 + 多层楼 + 绿地），
    街边一圈行道树。楼的大小、层数、颜色都用按街区位置定种子的独立随机数，不动全局随机数（种树除外）。"""
    b = B("City")
    n_blk = n_tw = n_low = n_tree = 0
    x = x0s
    while x + bw < x1s:
        y = y0s
        while y + bd < y1s:
            cx, cy = x + bw / 2, y + bd / 2
            rs = random.Random(int(round(cx * 131 + cy * 977)) + 7)
            rim = max(isl_rho(cx + sx * (bw + street) / 2, cy + sy * (bd + street) / 2)[0] for sx in (-1, 1) for sy in (-1, 1))
            ok = rs.random() < density
            if lake_depth(cx, cy) < -6 and ground(cx, cy) < 2.0 and not blocked(cx, cy) and rim < 0.985 and ok:
                gz = max(ground(cx + sx * bw / 2, cy + sy * bd / 2) for sx in (-1, 1) for sy in (-1, 1))
                box(b, cx, cy, gz - 0.35, bw + street, bd + street, 0.4, ASPHALT)
                box(b, cx, cy, gz + 0.05, bw - 0.8, bd - 0.8, 0.06, STONE)
                keep(cx, cy, max(bw, bd) * 0.75)
                CITY_RECTS.append((cx, cy, (bw + street) / 2, (bd + street) / 2))
                z0 = gz + 0.11
                lx, ly = bw / 2 - 0.55, bd / 2 - 0.6               # 地块内可建范围（半宽、半深）
                kind = ("res", "office", "mix", "res", "mix", "office", "res")[n_blk % 7]
                nfl = lambda lo, hi: rs.randint(lo, hi)
                if kind == "res":
                    rows = 3 if rs.random() < 0.65 else 2
                    wall = rs.choice((T_BEIGE, T_WARM, T_WARM, T_BRICK))
                    w, d = min(2 * lx, rs.uniform(3.0, 3.5)), rs.uniform(1.5, 1.8)
                    fl = nfl(floors[0], floors[1] - 2)
                    pitch = 2 * ly / rows
                    for i in range(rows):
                        ty = cy - ly + pitch * (i + 0.5) + rs.uniform(-0.12, 0.12)
                        tx = cx + rs.uniform(-1, 1) * max(0.0, lx - w / 2)
                        tower_slab(b, tx, ty, w, d, fl + rs.choice((0, 0, 1, -1)), z0, rs, wall)
                        n_tw += 1
                        if i > 0:                                  # 楼间绿地（一条草坪）
                            box(b, cx, cy - ly + pitch * i, z0, 2 * lx - 0.6, 0.42, 0.04, LAWN)
                elif kind == "office":
                    sg = 1 if rs.random() < 0.5 else -1
                    w, d = rs.uniform(2.6, 3.1), rs.uniform(2.4, 3.0)
                    tx, ty = cx + rs.uniform(-0.2, 0.2), cy + sg * (ly - d / 2 - 0.5)
                    pw, pd = min(2 * lx, w + rs.uniform(0.5, 0.9)), d + 0.9
                    tower_podium(b, cx, cy + sg * (ly - pd / 2), pw, pd, z0, True)
                    tower_glass(b, tx, ty, w, d, nfl(floors[0] + 2, floors[1] + 1), z0, rs)
                    n_tw += 1
                    w2, d2 = rs.uniform(2.8, 3.4), rs.uniform(1.5, 1.8)
                    lowrise(b, cx + rs.uniform(-0.2, 0.2), cy - sg * (ly - d2 / 2), w2, d2, nfl(3, 5), z0, rs)
                    n_low += 1
                    box(b, cx, cy - sg * (ly - d2 - 1.0), z0, 2 * lx - 0.8, 0.9, 0.04, LAWN)
                else:
                    sg = 1 if rs.random() < 0.5 else -1
                    wall = rs.choice((T_WARM, T_GREY, T_BEIGE))
                    w, d = rs.uniform(2.4, 2.9), rs.uniform(2.2, 2.7)
                    tower_strip(b, cx + rs.uniform(-0.3, 0.3), cy + sg * (ly - d / 2 - 0.2), w, d, nfl(floors[0] + 1, floors[1]), z0, rs, wall)
                    n_tw += 1
                    d2 = rs.uniform(1.5, 1.8)
                    lowrise(b, cx + rs.uniform(-0.2, 0.2), cy - sg * (ly - d2 / 2), rs.uniform(2.8, 3.4), d2, nfl(3, 5), z0, rs)
                    n_low += 1
                    u0, u1 = -(ly - d2) + 0.55, (ly - 0.2 - d) - 0.55     # 两栋楼之间的空当（沿 sg 方向）
                    if u1 - u0 >= 2.3:
                        d3 = 1.5
                        lowrise(b, cx + rs.uniform(-0.3, 0.3), cy + sg * (u0 + d3 / 2), rs.uniform(2.6, 3.2), d3, nfl(3, 4), z0, rs)
                        n_low += 1
                        u0 += d3 + 0.45
                    if u1 - u0 >= 0.4:
                        box(b, cx, cy + sg * (u0 + u1) / 2, z0, 2 * lx - 0.8, u1 - u0, 0.04, LAWN)
                # 行道树：街区东西两侧的人行道各一排，南北两头各两棵
                spots = [(cx + sx * (bw / 2 + 0.12), cy - bd / 2 + bd * (k + 0.5) / 5 + rs.uniform(-0.2, 0.2)) for sx in (-1, 1) for k in range(5)]
                spots += [(cx + sx * 1.2, cy + sy * (bd / 2 + 0.12)) for sx in (-1, 1) for sy in (-1, 1)]
                for (tx, ty) in spots:
                    kd, ss = rs.random(), rs.uniform(0.85, 1.15)
                    if plant("ginkgo" if kd < 0.35 else "tree", tx, ty, ss, z=gz + 0.04) is not None or WEB:
                        n_tree += 1
                n_blk += 1
            y += bd + street
        x += bw + street
    b.build()
    print(f"[wl] city: blocks={n_blk}, towers={n_tw}, lowrise={n_low}, street trees={n_tree}, types={TOWER_N}")

def pick(pairs):
    r = random.random()
    acc = 0.0
    for v, pr in pairs:
        acc += pr
        if r < acc:
            return v
    return pairs[-1][0]

def town(x0s, y0s, x1s, y1s, bw=11.0, bd=9.0, street=2.2, density=0.85, flat_x=68.0):
    """街区式老城：奇数列错位的街区、尺寸随机的街道，房屋在墙面/屋顶/层数/朝向上各有变化，
    离湖远的街区混入平顶楼房，少量街区做成小公园或公共建筑。"""
    bb = B("Town")
    x, col = x0s, 0
    while x + bw * 0.8 < x1s:
        bwc = bw + random.uniform(-1.5, 1.5)
        y = y0s + (bd * 0.45 if col % 2 else 0.0)
        while y + bd * 0.8 < y1s:
            bdc = bd + random.uniform(-1.0, 1.0)
            cx, cy = x + bwc / 2, y + bdc / 2
            ok = (lake_depth(cx, cy) < -4 and ground(cx, cy) < 1.6 and isl_rho(cx, cy)[0] < 0.94
                  and not blocked(cx, cy) and random.random() < density)
            if ok:
                gz = max(ground(cx + sx * bwc / 2, cy + sy * bdc / 2) for sx in (-1, 1) for sy in (-1, 1))
                box(bb, cx, cy, gz - 0.35, bwc + street * 1.3, bdc + street * 1.3, 0.40, ASPHALT)
                box(bb, cx, cy, gz - 0.35, bwc - 0.1, bdc - 0.1, 0.42, STONE)
                keep(cx, cy, max(bwc, bdc) * 0.75)
                rr = random.random()
                if rr < 0.08:   # 小公园 / 小广场
                    box(bb, cx, cy, gz + 0.07, bwc - 1.6, bdc - 1.6, 0.05, LAWN if random.random() < 0.6 else STONE)
                    for i in range(3):
                        plant(random.choice(["tree", "ginkgo", "willow", "maple"]), cx + random.uniform(-bwc / 3, bwc / 3), cy + random.uniform(-bdc / 3, bdc / 3), random.uniform(1.1, 1.5), z=gz + 0.1)
                    if random.random() < 0.5:
                        pavilion_jn(bb, cx, cy, 0.9, 0.8, n=6, z0=gz + 0.1)
                elif rr < 0.17:  # 公共建筑
                    hall_jn(bb, cx, cy, random.uniform(3.2, 4.2), random.uniform(2.0, 2.6), 1.15, z0=gz + 0.07, double=random.random() < 0.5, stair=True)
                else:
                    far = cx > flat_x
                    for row, sy in ((0, -1), (1, 1)):
                        n = random.randint(3, 5) if bwc > 8 else random.randint(2, 3)
                        for k in range(n):
                            w = bwc / n - random.uniform(0.4, 0.7)
                            hx = x + w / 2 + 0.3 + k * (bwc / n) + random.uniform(-0.1, 0.1)
                            hy = cy + sy * (bdc / 2 - random.uniform(1.1, 1.5))
                            wall = pick([(WHITE_WALL, 0.55), (FACADE, 0.2), (GREYBRICK, 0.12), (FACADE2, 0.08), (YELLOW_WALL, 0.05)])
                            roof = pick([(DARK_TILE, 0.72), (GREY_TILE2, 0.2), (BRONZE_TILE, 0.08)])
                            h = random.uniform(0.7, 1.2) + (0.5 if random.random() < 0.2 else 0.0)
                            ang = random.uniform(-0.07, 0.07) + (math.pi / 2 if random.random() < 0.12 else 0.0)
                            house(hx, hy, w, random.uniform(1.7, 2.4), h, ang, wall=wall, roof=roof,
                                  flat=far and random.random() < 0.3, floors=random.randint(2, 4))
                    if random.random() < 0.8:
                        plant(random.choice(["tree", "tree", "willow", "ginkgo", "maple"]), cx + random.uniform(-2, 2), cy + random.uniform(-0.8, 0.8), random.uniform(1.1, 1.6), z=gz + 0.07)
                    if random.random() < 0.5:
                        plant("bush", cx + random.uniform(-3, 3), cy + random.uniform(-0.6, 0.6), random.uniform(0.8, 1.2), z=gz + 0.07)
                if random.random() < 0.5:
                    plant("tree", x + bwc + street / 2, y + random.uniform(1, bdc - 1), random.uniform(1.0, 1.4))
            y += bdc + street * random.uniform(0.8, 1.3)
        x += bwc + street
        col += 1
    bb.build()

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
def dock(x, y, ang, n, L=2.2, W=0.85):
    """码头：伸入湖中的石砌栈桥，两侧成排停靠的游船（不带尾迹）。"""
    b = B("Dock")
    c, s = math.cos(ang), math.sin(ang)
    length = n * (W + 0.25) / 2 + 1.0
    rbox(b, x + c * length / 2, y + s * length / 2, -0.25, length, 0.55, 0.55, GRANITE, ang)
    for i in range(4):
        rbox(b, x + c * (0.8 + i * (length - 1.2) / 3), y + s * (0.8 + i * (length - 1.2) / 3), 0.3, 0.08, 0.08, 0.3, COLUMN, ang)
    b.build()
    keep(x + c * length / 2, y + s * length / 2, length / 2 + 1.5)
    for i in range(n):
        side = -1 if i % 2 == 0 else 1
        d = 1.0 + (i // 2) * (W + 0.25)
        bx = x + c * d - s * side * (0.28 + L / 2 - 0.3)
        by = y + s * d + c * side * (0.28 + L / 2 - 0.3)
        boat(bx, by, ang + side * math.pi / 2 + random.uniform(-0.05, 0.05), L * random.uniform(0.9, 1.05), W, True)

def wake(x, y, ang, L, W, big):
    """船只尾迹：船尾两条开尔文斜波白沫带（半角 19.5°）+ 船尾扰动带，向后淡出。"""
    b = B("Wake")
    th = math.radians(19.5)
    Lw = L * (1.9 if big else 1.6)
    def ribbon(p0, p1, w0, w1, n=10):
        dx, dy = p1[0] - p0[0], p1[1] - p0[1]
        Ls = math.hypot(dx, dy); nx, ny = -dy / Ls, dx / Ls
        rows = []
        for i in range(n + 1):
            tt = i / n
            cx, cy, ww = p0[0] + dx * tt, p0[1] + dy * tt, w0 + (w1 - w0) * tt
            rows.append(((cx - nx * ww, cy - ny * ww, 0.012), (cx + nx * ww, cy + ny * ww, 0.012)))
        verts = [q for r in rows for q in r]
        faces, uvs = [], []
        for i in range(n):
            o = i * 2; q = o + 2
            faces.append((o, o + 1, q + 1, q))
            t0, t1 = i / n, (i + 1) / n
            uvs.append([(t0, 0.0), (t0, 1.0), (t1, 1.0), (t1, 0.0)])
        b.add(verts, faces, WAKE, uvs)
    s0 = -L * 0.45
    for sg in (-1, 1):
        ribbon((s0, sg * W * 0.28), (s0 - Lw * math.cos(th), sg * (W * 0.28 + Lw * math.sin(th))), W * 0.12, W * 0.30)
    ribbon((s0 + L * 0.05, 0.0), (s0 - Lw * 0.85, 0.0), W * 0.46, W * 0.16)
    b.build(loc=(x, y, 0), rot=ang)

def reeds(cx, cy, n, r=0.9, z0=-0.25):
    """岸边芦苇丛：细杆 + 穗头，秋季枯黄。"""
    b = B("Reeds")
    for i in range(n):
        a = random.uniform(0, 6.28); rr = r * math.sqrt(random.random())
        x, y = cx + rr * math.cos(a), cy + rr * math.sin(a)
        h = random.uniform(0.55, 0.95)
        lx, ly = random.uniform(-0.12, 0.12), random.uniform(-0.12, 0.12)
        rod(b, (x, y, z0), (x + lx, y + ly, z0 + h), 0.026, REED)
        cone(b, x + lx, y + ly, z0 + h - 0.03, 0.045, 0.015, 0.16, REED_HEAD, n=5, uv=False)
    b.build()

def blocked_r(x, y, k=1.0):
    return any(math.hypot(x - kx, y - ky) < kr * k for (kx, ky, kr) in KEEP)

ROAD_PTS = []   # (x, y, ang)
def road_seg(b, x, y, ang, L=1.3, W=0.95):
    gz = max(surface(x + dx, y + dy) for dx in (-0.45, 0.45) for dy in (-0.45, 0.45))
    rbox(b, x, y, gz - 0.10, L + 0.02, W + 0.26, 0.15, KERB, ang)     # 人行道
    rbox(b, x, y, gz - 0.10, L + 0.02, W, 0.14, ASPHALT, ang)         # 车道
    ROAD_PTS.append((x, y, ang, gz + 0.04))
    keep(x, y, 0.6)

def car(b, x, y, ang, z):
    m = random.choice(CARS)
    L, W = random.uniform(0.16, 0.22), 0.085
    rbox(b, x, y, z, L, W, 0.05, m, ang)
    rbox(b, x - L * 0.05, y, z + 0.05, L * 0.55, W * 0.88, 0.04, GLASS, ang)

def boulder(b, cx, cy, cz, rr, seed, mat=None):
    """一块石头：圆角方块压扁、随机削几刀、表面略微起伏。用自己的随机数（seed）。"""
    R_ = random.Random(seed)
    n = 1 if WEB else 2
    rad = (rr * R_.uniform(0.85, 1.3), rr * R_.uniform(0.65, 1.0), rr * R_.uniform(0.5, 0.85))
    rot = mathutils.Euler((R_.uniform(-0.25, 0.25), R_.uniform(-0.2, 0.2), R_.uniform(0, math.pi))).to_matrix()
    cuts = []
    for _ in range(3):
        u = mathutils.Vector((R_.uniform(-1, 1), R_.uniform(-1, 1), R_.uniform(-0.2, 1))).normalized()
        cuts.append((u, R_.uniform(0.5, 0.82)))
    idx, V, F = {}, [], []
    def vid(i, j, k):
        q = idx.get((i, j, k))
        if q is None:
            p = mathutils.Vector((2.0 * i / n - 1.0, 2.0 * j / n - 1.0, 2.0 * k / n - 1.0))
            p /= (abs(p.x) ** 3.5 + abs(p.y) ** 3.5 + abs(p.z) ** 3.5) ** (1 / 3.5)
            for (u, h) in cuts:
                e = p.dot(u) - h
                if e > 0:
                    p -= u * e
            p *= 1.0 + R_.uniform(-0.06, 0.06)
            p = rot @ mathutils.Vector((p.x * rad[0], p.y * rad[1], p.z * rad[2]))
            q = idx[(i, j, k)] = len(V)
            V.append((cx + p.x, cy + p.y, cz + p.z))
        return q
    for a_ in range(n):
        for b_ in range(n):
            F.append((vid(n, a_, b_), vid(n, a_ + 1, b_), vid(n, a_ + 1, b_ + 1), vid(n, a_, b_ + 1)))
            F.append((vid(0, a_, b_), vid(0, a_, b_ + 1), vid(0, a_ + 1, b_ + 1), vid(0, a_ + 1, b_)))
            F.append((vid(a_, n, b_), vid(a_, n, b_ + 1), vid(a_ + 1, n, b_ + 1), vid(a_ + 1, n, b_)))
            F.append((vid(a_, 0, b_), vid(a_ + 1, 0, b_), vid(a_ + 1, 0, b_ + 1), vid(a_, 0, b_ + 1)))
            F.append((vid(a_, b_, n), vid(a_ + 1, b_, n), vid(a_ + 1, b_ + 1, n), vid(a_, b_ + 1, n)))
            F.append((vid(a_, b_, 0), vid(a_, b_ + 1, 0), vid(a_ + 1, b_ + 1, 0), vid(a_ + 1, b_, 0)))
    b.add(V, F, mat or ROCK)

def ico_lite(*a, sub=1, **k):
    """小球（花、山岩）：网页导出时降到最低面数。先按原细分生成一遍，使随机数的消耗与成图一致，两边布局才相同。"""
    v, f = icosphere(*a, sub=sub, **k)
    if WEB:
        st = random.getstate()
        v, f = icosphere(*a, sub=0, **k)
        random.setstate(st)
    return v, f

def flower_bed(b, cx, cy, w, d, ang):
    gz = ground(cx, cy)
    rbox(b, cx, cy, gz, w, d, 0.12, HEDGE, ang)
    m = random.choice(FLOWERS)
    c, s = math.cos(ang), math.sin(ang)
    k = 0
    for i in range(int(w / 0.22)):
        for j in range(int(d / 0.22)):
            lx, ly = -w / 2 + 0.11 + i * 0.22 + random.uniform(-0.04, 0.04), -d / 2 + 0.11 + j * 0.22 + random.uniform(-0.04, 0.04)
            v, f = ico_lite(cx + lx * c - ly * s, cy + lx * s + ly * c, gz + 0.14, random.uniform(0.07, 0.10), sub=1, squash=0.7)
            b.add(v, f, m if random.random() < 0.85 else HEDGE)
            k += 1
    keep(cx, cy, max(w, d) * 0.6)

def shore_park():
    """环湖公园带：北山路/南山路/杨公堤方向的环湖道路（遇建筑外移）、湖滨路、路上车辆、
    沿路花坛、几处广场与通向湖边的小径。"""
    b = B("ShorePark")
    n_seg = 0
    keep0 = list(KEEP)                                  # 只让建筑挡路；路自己和花坛的禁区不算
    def built(x, y):
        return any(math.hypot(x - kx, y - ky) < kr * 0.85 for (kx, ky, kr) in keep0)
    last, placed = None, []
    for (sx_, sy_, nx, ny) in shore_walk(0.3):
        for off in (5.2, 6.6, 8.0):
            x, y = sx_ + nx * off, sy_ + ny * off
            if x > 56.5:
                break                                   # 东岸由湖滨路承担
            if lake_depth(x, y) > -(off - 0.6):         # 岬角背后法线会聚、港汊对岸太近：这一档不放
                continue
            if ground(x, y) > 1.4 or isl_rho(x, y)[0] > 0.93 or built(x, y):
                continue
            if last is not None and math.hypot(x - last[0], y - last[1]) < 1.25:
                break
            if any(math.hypot(x - qx, y - qy) < 1.1 for (qx, qy) in placed[:-4]):
                break                                   # 已经有路经过这里（岬角两侧的路在背后汇合）
            if last is not None and math.hypot(x - last[0], y - last[1]) < 2.6:
                # 一段路 = 上一个点到这个点，首尾相接，湾里法线发散时也不留缝
                mx, my, d = (x + last[0]) / 2, (y + last[1]) / 2, math.hypot(x - last[0], y - last[1])
                ang = math.atan2(y - last[1], x - last[0])
                road_seg(b, mx, my, ang, L=d + 0.04)
                n_seg += 1
                if random.random() < 0.09 and off == 5.2:     # 路侧花坛（湖一侧）
                    fx, fy = sx_ + nx * 4.1, sy_ + ny * 4.1
                    if not built(fx, fy) and ground(fx, fy) < 1.2 and lake_depth(fx, fy) < -3.0:
                        flower_bed(b, fx, fy, random.uniform(1.2, 2.0), random.uniform(0.5, 0.8), ang)
            last = (x, y)
            placed.append(last)
            break
    y = -58.0
    while y < 58.0:                                     # 湖滨路（东岸，南北向）
        if not blocked_r(59.3, y, 0.6):
            road_seg(b, 59.3, y, math.pi / 2)
            n_seg += 1
        y += 1.25
    # 行道树：路两侧交替，法桐/银杏为主
    for (x, y, ang, z) in ROAD_PTS:
        if random.random() < 0.42:
            s = random.choice((-1, 1))
            nx, ny = -math.sin(ang), math.cos(ang)
            tx, ty = x + nx * 0.95 * s, y + ny * 0.95 * s
            if not blocked_r(tx, ty, 0.5) and ground(tx, ty) < 1.4:
                plant(pick([("tree", 0.6), ("ginkgo", 0.3), ("willow", 0.1)]), tx, ty, random.uniform(1.2, 1.6), z=ground(tx, ty))
    # 车辆
    n_car = 0
    for (x, y, ang, z) in ROAD_PTS:
        if random.random() < 0.33:
            s = random.choice((-1, 1))
            nx, ny = -math.sin(ang), math.cos(ang)
            car(b, x + nx * 0.24 * s, y + ny * 0.24 * s, ang + (0.0 if s > 0 else math.pi), z)
            n_car += 1
    # 广场 + 小径 + 花坛
    n_plaza = 0
    for (px, py) in ((38.5, 62.5), (51.0, -48.5), (-12.5, -62.8), (-50.5, 59.0), (57.0, 22.0), (57.0, -26.0), (48.0, 43.0),
                     (18.5, 66.8), (-17.5, 64.8), (-56.0, 32.6), (-51.0, -10.0), (42.5, 51.5)):
        if blocked_r(px, py, 0.8) or ground(px, py) > 1.3 or isl_rho(px, py)[0] > 0.93:
            continue
        gz = ground(px, py)
        box(b, px, py, gz, 4.2, 3.0, 0.09, STONE)
        keep(px, py, 2.4)
        for (sx, sy) in ((-1, -1), (1, 1)):
            flower_bed(b, px + sx * 1.4, py + sy * 0.9, 1.0, 0.5, 0.0)
        for i in range(4):
            plant("bush", px + random.uniform(-2.6, 2.6), py + random.choice((-1, 1)) * random.uniform(1.6, 2.0), random.uniform(0.7, 1.0), z=gz + 0.05)
        # 小径：广场 → 湖边
        sx_, sy_, _, _ = shore_near(px, py)
        dx, dy = sx_ - px, sy_ - py
        L = math.hypot(dx, dy); dx, dy = dx / L, dy / L
        s = 1.8
        while s < 60:
            x, y = px + dx * s, py + dy * s
            if lake_depth(x, y) > -1.2:
                break
            if not blocked_r(x, y, 0.7):
                rbox(b, x, y, ground(x, y) - 0.02, 0.6, 0.38, 0.06, STONE, math.atan2(dy, dx))
            s += 0.55
        n_plaza += 1
    b.build()
    print(f"[wl] shore park: road segments={n_seg}, cars={n_car}, plazas={n_plaza}")

def embankment():
    """沿湖石砌驳岸：顺岸线的花岗岩条石；山脚与部分岸段留作自然岸，缺口处补芦苇。"""
    b = B("Embankment")
    n_curb, n_reed = 0, 0
    for (sx_, sy_, nx, ny) in shore_walk(1.2):
        x, y = sx_ + nx * 0.35, sy_ + ny * 0.35
        ang = math.atan2(nx, -ny)                        # 岸线切向
        natural = ground(sx_ + nx * 3.0, sy_ + ny * 3.0) > 1.6
        gap = fbm(sx_ * 0.085 + 1, sy_ * 0.085 + 3, 2) > 0.60
        if not blocked(x, y) and not natural and not gap:
            rbox(b, x, y, -0.35 + random.uniform(-0.03, 0.03), 1.25, 0.5, 0.66, GRANITE, ang)
            n_curb += 1
        elif (gap or natural) and not blocked(x, y) and random.random() < 0.3:
            reeds(sx_ - nx * 0.2, sy_ - ny * 0.2, random.randint(22, 40), r=random.uniform(0.7, 1.1))
            n_reed += 1
    b.build()
    print(f"[wl] embankment segments={n_curb}, reed patches={n_reed}")

# ----------------------------------------------------------------------------- 场景布置
# 孤山上的殿、亭。建筑整体放大 1.4 倍以后位置没重排：平湖秋月的亭和旁边的殿、中山公园的门和它前面的殿、西泠印社和旁边的亭
# 屋顶互相插在一起，临水一排的台基有两个角在水里。这里重新排开；每项是 (名字, 新位置, 原位置)，避让范围仍登记在原位置。
GUSHAN = [("楼外楼", (0.8, 42.6), (2.0, 41.5)), ("文澜阁", (-8.0, 45.7), (-2.5, 45.5)), ("平湖秋月", (-5.3, 41.3), (-5.5, 41.2)),
          ("孤山南殿", (-20.0, 42.0), (-8.5, 41.6)), ("西泠印社", (-16.0, 47.0), (-16.0, 47.0)), ("印社西殿", (-20.5, 46.0), (-20.5, 46.0)),
          ("印社亭", (-11.6, 49.5), (-13.0, 48.5)), ("孤山西亭", (-25.0, 46.5), (-25.0, 46.5)), ("中山公园", (-14.0, 42.3), (-11.0, 43.0))]
GUSHAN_SIZE = {"楼外楼": (4.2, 2.4), "文澜阁": (3.2, 2.0), "平湖秋月": 1.3, "孤山南殿": (3.0, 1.5), "西泠印社": (2.6, 1.6),
               "印社西殿": (2.2, 1.4), "印社亭": 1.0, "孤山西亭": 1.0, "中山公园": (3.4, 1.8)}
JINGCI = (9.8, -66.9, 11.6, 4.8)        # 净慈寺：中心和宽、深。原来在 (10, -70.5)、9 × 9，后半截压在南屏山的陡坡上
def plan_sites():
    """建地形之前先定好坡上建筑脚下的台地（地形网格要用）。不动随机数。"""
    for (nm, (x, y), old) in GUSHAN:
        s = GUSHAN_SIZE[nm]
        if nm == "平湖秋月":
            continue                                             # 水榭：台基本来就立在水里
        hx, hy = ((s[0] * BS + 0.5) / 2, (s[1] * BS + 0.5) / 2) if isinstance(s, tuple) else (s * BS + 0.4, s * BS + 0.4)
        pad_site(nm, x, y, hx, hy)
    pad_site("曲院殿", -53.6, 37.6, (3.0 * BS + 0.5) / 2, (1.6 * BS + 0.5) / 2)
    pad_site("净慈寺", JINGCI[0], JINGCI[1], JINGCI[2] / 2 + 0.3, JINGCI[3] / 2 + 0.3, frac=0.42, margin=0.2)
    print(f"[wl] pads: { {k: (round(v, 2) if v is not None else None) for k, v in SITE_Z.items()} }")

def build_scene():
    make_variants()
    plan_sites()
    island()

    # ---- 苏堤（六桥）与白堤（锦带桥、断桥）
    causeway("SuDi", [(-37.3, -61.4), (-38.5, -30.0), (-39.0, 0.0), (-38.0, 25.0), (-36.2, 56.6)], 2.6,
             [(s, s + 5.5, 0.9) for s in (14, 32, 50, 68, 86, 103)])
    causeway("BaiDi", [(-4.0, 47.2), (10.0, 50.0), (24.0, 52.8), (35.8, 56.3)], 2.3,
             [(13.0, 17.5, 0.8), (30.0, 35.5, 1.15)], peach=True, tree_step=2.8)
    # 西泠桥：孤山西北角 → 北岸（跨过北里湖西口；原来和苏堤北端一样埋在岸上）
    b = B("XilingBridge")
    arch_bridge(b, (-29.5, 49.9), (-29.9, 57.4), 2.0, 0.36, 0.9)
    b.build()
    keep(-29.7, 53.6, 4)
    SHORE_LINES.append(([(-29.5, 49.9), (-29.9, 57.4)], 1.0))
    lake_water()

    # ---- 孤山：楼外楼、平湖秋月、西泠印社、文澜阁、中山公园
    b = B("GuShan")
    GP = {nm: (new, old) for (nm, new, old) in GUSHAN}
    def g_hall(nm, w, d, h, **kw):
        (x, y), (ox, oy) = GP[nm]
        hall_jn(b, x, y, w, d, h, z0=SITE_Z.get(nm), kz=(ox, oy, max(w, d) * BS * 0.7 + 0.5), name=nm, **kw)
        CLEAR.append((x - w * BS / 2 - 0.9, y - d * BS / 2 - 0.9, x + w * BS / 2 + 0.9, y + d * BS / 2 + 0.9))
    def g_pav(nm, r, h, **kw):
        (x, y), (ox, oy) = GP[nm]
        pavilion_jn(b, x, y, r, h, z0=SITE_Z.get(nm), kz=(ox, oy, r * BS + 0.8), name=nm, **kw)
        CLEAR.append((x - r * BS - 1.0, y - r * BS - 1.0, x + r * BS + 1.0, y + r * BS + 1.0))
    g_hall("楼外楼", 4.2, 2.4, 1.3, double=True, stair=True)
    g_hall("文澜阁", 3.2, 2.0, 1.0)
    g_pav("平湖秋月", 1.3, 0.9, n=6)                                          # 水榭
    g_hall("孤山南殿", 3.0, 1.5, 0.8, ridge=0.8)
    g_hall("西泠印社", 2.6, 1.6, 0.9)
    g_hall("印社西殿", 2.2, 1.4, 0.8)
    g_pav("印社亭", 1.0, 0.85, n=4)
    g_pav("孤山西亭", 1.0, 0.8, n=6)
    g_hall("中山公园", 3.4, 1.8, 1.0, roof=DARK_TILE, wall=YELLOW_WALL)       # 中山公园门
    b.build()
    for i in range(34):
        x, y = random.uniform(-32, 1), random.uniform(41, 51)
        iz = island_z(x, y)
        if iz and iz[1] == 'land' and not blocked(x, y):
            plant("tree" if random.random() < 0.7 else "pine", x, y, random.uniform(1.2, 1.6))
    for x in range(-30, 6, 3):
        xx = x + random.uniform(-0.6, 0.6)
        y = 46 - 6.0 * math.sqrt(max(0.0, 1 - ((xx + 19) / 15.5) ** 2)) + 0.6
        if not blocked(xx, y):
            plant("willow", xx, y, random.uniform(1.2, 1.5))

    # ---- 小瀛洲（三潭印月）：九曲桥、亭台、三潭
    b = B("XiaoYingZhou")
    cx, cy = -10.0, -24.0
    pavilion_jn(b, cx, cy - 9.6, 1.1, 0.85, n=4, z0=0.34)                    # 我心相印亭
    pavilion_jn(b, cx, cy + 9.6, 1.2, 0.9, n=6, z0=0.34, double=True)
    hall_jn(b, cx + 9.6, cy, 1.4, 2.6, 0.8, z0=0.34, ridge=0.8)
    hall_jn(b, cx - 9.6, cy, 1.4, 2.6, 0.8, z0=0.34, ridge=0.8)
    pavilion_jn(b, cx, cy, 0.9, 0.8, n=6, z0=0.34)
    zigzag(b, [(cx + 1.0, cy + 1.2), (cx + 3.0, cy + 1.2), (cx + 3.0, cy + 3.4), (cx + 5.5, cy + 3.4), (cx + 5.5, cy + 6.0), (cx + 8.9, cy + 6.0)])
    zigzag(b, [(cx - 1.0, cy - 1.2), (cx - 3.2, cy - 1.2), (cx - 3.2, cy - 3.6), (cx - 6.0, cy - 3.6), (cx - 6.0, cy - 6.2), (cx - 8.9, cy - 6.2)])
    for (x, y) in ((-13.5, -37.0), (-10.0, -38.0), (-6.5, -37.0)):
        stone_lantern(b, x, y)
    b.build()
    for i in range(20):
        a = 2 * math.pi * i / 20 + 0.1
        x, y = cx + 9.9 * math.cos(a), cy + 9.9 * math.sin(a)
        if not blocked(x, y):
            plant("willow" if i % 3 else "tree", x, y, random.uniform(1.0, 1.3), z=0.3)
    for (sx, sy) in ((1, 1), (-1, 1), (1, -1), (-1, -1)):
        lotus_patch(cx + sx * 4.8, cy + sy * 4.8, 3.0, 70)

    # ---- 湖心亭、阮公墩
    b = B("HuXinTing")
    pavilion_jn(b, 6.0, -2.0, 1.7, 1.1, n=6, z0=0.36, double=True)
    rail(b, [(6 + 2.5 * math.cos(2 * math.pi * i / 10), -2 + 2.5 * math.sin(2 * math.pi * i / 10)) for i in range(10)], 0.36, step=0.6)
    pavilion_jn(b, -6.0, 12.0, 1.0, 0.85, n=6, z0=0.36)
    b.build()
    for i in range(5):
        a = 2 * math.pi * i / 5
        plant("willow", -6 + 1.8 * math.cos(a), 12 + 1.8 * math.sin(a), 1.0, z=0.33)
    for i in range(4):
        a = 2 * math.pi * i / 4 + 0.4
        plant("tree", 6 + 2.1 * math.cos(a), -2 + 2.1 * math.sin(a), 0.9, z=0.33)

    # ---- 南岸：雷峰塔（夕照山）、净慈寺、长桥
    b = B("SouthShore")
    zl = ground(27.5, -62.0) - 0.5                                            # 雷峰塔：夕照山伸进湖里成了岬角，塔跟着山往湖边挪
    prism(b, 27.5, -62.0, zl - 3.2, 3.6, 2.7, GRANITE, n=8)                   # 山顶不平，塔基下再垫一层石台
    pagoda(b, 27.5, -62.0, zl, 5, 2.4, 1.1, shrink=0.9, eave=0.6)
    hall_jn(b, -19.5, -64.0, 3.2, 1.8, 0.9)
    hall_jn(b, -3.5, -65.8, 3.6, 2.0, 1.0, double=True)
    pavilion_jn(b, 18.0, -62.6, 1.1, 0.85, n=6)
    # 净慈寺（黄墙）：挪到南屏山脚下湖边的平地上，三座殿并排、门朝北对着湖；脚下垫一块台地
    _compound_old_keeps(10.0, -70.5, 9.0, 9.0, 3)
    compound(b, JINGCI[0], JINGCI[1], JINGCI[2], JINGCI[3], YELLOW_WALL, [(3.8, 1.9, 2.0, True)], face=1,
             z0=SITE_Z.get("净慈寺"), side=(1.8, 1.5, 1.1), tag="净慈寺")
    arch_bridge(b, (36.2, -59.3), (44.2, -58.6), 1.6, 0.34, 0.7)              # 长桥：横跨东南角的小港汊口
    SHORE_LINES.append(([(36.2, -59.3), (44.2, -58.6)], 0.8))
    keep(40.2, -59.0, 4.6)
    pavilion_jn(b, 47.0, -57.6, 1.2, 0.9, n=6)
    KH = lambda x, y, w, d: (x, y, max(w, d) * BS * 0.7 + 0.5)               # 挪了一点位置的殿：避让范围登记在原处
    hall_jn(b, -24.9, -66.2, 3.0, 1.8, 0.9, kz=KH(-24.5, -66.0, 3.0, 1.8))    # 花港观鱼一带（原来和东边的殿屋檐相碰）
    pavilion_jn(b, -46.5, -54.7, 1.2, 0.9, n=6)
    pavilion_jn(b, -13.4, -57.6, 1.2, 0.9, n=6, double=True)                 # 南岸岬头的亭
    hall_jn(b, -51.0, -51.3, 2.8, 1.6, 0.9, kz=KH(-50.8, -51.6, 2.8, 1.6))
    b.build()

    # ---- 北岸：保俶塔（宝石山）、岳王庙、曲院风荷、断桥残雪
    b = B("NorthShore")
    zb = ground(16.0, 76.5)
    pagoda(b, 16.0, 76.5, zb, 7, 0.9, 0.8, shrink=0.93, body=GREYBRICK, roof=DARK_TILE, eave=0.38, slim=True)
    hall_jn(b, 27.5, 65.4, 3.0, 1.8, 0.9)
    hall_jn(b, -34.6, 60.6, 3.2, 1.8, 1.0, double=True)
    _compound_old_keeps(-44.0, 64.0, 7.0, 7.0, 2)
    compound(b, -44.0, 64.0, 7.0, 7.0, RED_WALL, [(3.6, 1.5, 1.1, False), (4.2, 1.6, 1.6, True)], tag="岳王庙")   # 岳王庙（红墙）
    pavilion_jn(b, -49.6, 33.8, 1.3, 0.95, n=6, double=True)                  # 曲院风荷
    hall_jn(b, -53.6, 37.6, 3.0, 1.6, 0.9, z0=SITE_Z.get("曲院殿"), kz=(-53.2, 36.9, 3.0 * BS * 0.7 + 0.5), name="曲院殿")
    CLEAR.append((-53.6 - 3.0, 37.6 - 2.1, -53.6 + 3.0, 37.6 + 2.1))
    zigzag(b, [(-50.0, 31.6), (-50.0, 29.0), (-47.5, 29.0), (-47.5, 26.0), (-45.0, 26.0), (-45.0, 23.0)])
    pavilion_jn(b, 37.2, 58.6, 1.1, 0.85, n=4)                                # 断桥残雪
    hall_jn(b, 10.0, 66.0, 3.2, 1.8, 0.9)
    hall_jn(b, -10.5, 64.0, 2.8, 1.6, 0.9)
    hall_jn(b, -25.5, 63.2, 3.0, 1.8, 1.0, double=True)
    b.build()
    lotus_patch(-50.0, 30.0, 7.5, 320)
    lotus_patch(-46.0, 18.0, 4.0, 90)
    lotus_patch(-49.0, 44.5, 3.5, 70)
    lotus_patch(-45.0, -12.0, 3.2, 60)
    lotus_patch(-57.5, 15.5, 4.5, 110)                                        # 茅家埠湾里的一片
    lotus_patch(-46.0, -40.0, 3.2, 60)
    lotus_patch(-30.0, -52.0, 3.5, 70)
    lotus_patch(-16.0, 55.5, 3.0, 55)                                         # 北里湖

    # ---- 东岸（湖滨）：集贤亭、柳浪闻莺、钱王祠、沿湖步道、城里的粉墙黛瓦
    b = B("EastShore")
    prism(b, 54.0, -6.0, -0.6, 2.4, 1.0, GRANITE, n=8)
    box(b, 55.8, -6.0, -0.4, 2.6, 0.9, 0.8, GRANITE)
    pavilion_jn(b, 54.0, -6.0, 1.5, 1.05, n=6, z0=0.4, double=True)          # 集贤亭
    pavilion_jn(b, 49.2, -41.4, 1.3, 0.95, n=6, double=True)                  # 柳浪闻莺
    _compound_old_keeps(63.0, -32.0, 7.0, 6.0, 2)
    compound(b, 63.0, -32.0, 7.0, 6.0, WHITE_WALL, [(4.0, 1.9, 1.6, True)], tag="钱王祠")                        # 钱王祠
    hall_jn(b, 61.5, 12.0, 4.0, 2.2, 1.2, double=True, stair=True)
    hall_jn(b, 61.0, 30.0, 3.2, 1.8, 1.0)
    hall_jn(b, 62.0, -14.0, 3.2, 1.8, 1.0)
    pavilion_jn(b, 56.5, 44.0, 1.1, 0.85, n=6)
    P_e, L_e = polyline([(57.5, -52.0), (58.3, -32.0), (58.8, -24.0), (58.2, -12.0), (58.2, 14.0), (57.8, 25.0), (55.0, 45.0)])
    s = 0.0
    while s < L_e:
        x, y, dx, dy = P_e(s)
        rbox(b, x, y, surface(x, y) - 0.02, 1.6, 0.9, 0.05, STONE, math.atan2(dy, dx))
        s += 1.5
    b.build()
    town(60.5, -62, 68.6, 62, bw=6.6, bd=9.0, street=2.0, density=0.95, flat_x=64.0)   # 湖滨老城（一列街区）
    city(68.8, -52, 74.6, 52, floors=(5, 9), bw=5.0, bd=9.0, street=1.8, density=0.92)   # 其后的现代城区：前排矮
    city(75.6, -38, 81.4, 38, floors=(7, 11), bw=5.0, bd=9.0, street=1.8, density=0.92)  # 后排高，天际线离湖越远越高
    for i in range(230):
        x, y = random.uniform(60, 84), random.uniform(-72, 72)
        if lake_depth(x, y) < -2 and ground(x, y) < 1.5 and not blocked(x, y):
            plant(random.choice(["tree", "tree", "willow", "ginkgo"]), x, y, random.uniform(1.3, 1.8))

    # ---- 驳岸与芦苇（曲院风荷、花港一带再补几丛）、环湖公园带
    embankment()
    shore_park()
    for (x, y) in ((-43.0, 28.0), (-44.5, 14.0), (-41.0, 36.0), (-46.6, -11.0), (-44.0, -38.0), (-28.0, -51.0), (-31.5, 44.5),
                   (-63.5, 18.5), (-61.0, -30.0), (-20.0, 58.0), (12.0, 60.8), (40.3, -64.0)):
        if not blocked(x, y):
            reeds(x, y, random.randint(28, 44), r=1.2)

    # ---- 船（含尾迹）
    for (x, y, a, L, W, c) in ((20.0, -12.0, 0.4, 4.4, 1.7, True), (-22.0, 8.0, 1.9, 4.2, 1.6, True), (14.0, 22.0, 2.8, 4.0, 1.6, True),
                               (36.0, -36.0, 0.9, 4.0, 1.5, True), (-20.0, -42.0, 2.3, 3.8, 1.5, True),
                               (30.0, 10.0, 1.2, 1.6, 0.6, False), (-28.0, 30.0, 0.3, 1.6, 0.6, False), (5.0, -45.0, 2.0, 1.5, 0.6, False),
                               (42.0, 30.0, 0.7, 1.5, 0.6, False), (-15.0, 25.0, 1.4, 1.6, 0.6, False), (24.0, 40.0, 2.6, 1.5, 0.6, False)):
        boat(x, y, a, L, W, c)
        wake(x, y, a, L, W, c)

    # ---- 游船群：湖滨码头、岳湖码头、花港码头；湖滨与苏堤附近散落的手划船
    dock(55.9, 4.0, math.pi, 8)                 # 湖滨（向西伸入湖中）
    dock(56.5, -22.0, math.pi, 6)
    dock(4.0, 61.9, -math.pi / 2, 6)            # 北里湖 / 北山路
    dock(-29.0, -63.6, math.pi / 2, 6)          # 花港观鱼（小南湖）
    for i in range(14):
        x, y = random.uniform(42.0, 53.0), random.uniform(-36.0, 20.0)
        if lake_depth(x, y) > 2.5 and shore_dist(x, y) > 1.5 and not blocked_r(x, y, 1.0):
            boat(x, y, random.uniform(0, 6.28), random.uniform(1.3, 1.7), 0.6, False)
    for i in range(8):
        x, y = random.uniform(-34.0, -26.0), random.uniform(-20.0, 20.0)
        if lake_depth(x, y) > 2.5 and shore_dist(x, y) > 1.5:
            boat(x, y, random.uniform(0, 6.28), random.uniform(1.3, 1.6), 0.6, False)
    for (x, y, a) in ((-12.0, 56.0, 0.3), (23.0, 59.3, 2.9), (-58.0, 12.0, 1.2), (-60.0, 19.5, 2.2), (-55.5, -30.5, 0.5), (-6.0, -57.0, 2.0)):
        if lake_depth(x, y) > 2.0 and shore_dist(x, y) > 1.2:
            boat(x, y, a, 1.5, 0.6, False)
    for (x, y, a) in ((40.0, 34.0, 1.1), (30.0, -30.0, 2.6), (-8.0, 30.0, 0.4), (12.0, 56.5, 3.3)):   # 再来几艘行驶中的画舫
        boat(x, y, a, 4.2, 1.6, True)
        wake(x, y, a, 4.2, 1.6, True)

    # ---- 沿湖垂柳
    for (sx_, sy_, nx, ny) in shore_walk(2.25, jitter=0.3):
        r = random.uniform(0.9, 1.6)
        x, y = sx_ + nx * r, sy_ + ny * r
        if blocked(x, y) or ground(x, y) > 1.3 or lake_depth(x, y) > -0.6:
            continue
        plant("willow" if random.random() < 0.75 else "tree", x, y, random.uniform(1.5, 2.0))
        if random.random() < 0.5:
            r2 = r + random.uniform(2.0, 4.0)
            x2, y2 = sx_ + nx * r2, sy_ + ny * r2
            if not blocked(x2, y2) and ground(x2, y2) < 2.5 and lake_depth(x2, y2) < -1.5:
                plant("tree" if random.random() < 0.6 else "pine", x2, y2, random.uniform(1.3, 1.7))

    # ---- 山林（实例化松树/阔叶树）：斑块密度、坡向树种、成片秋色、林窗岩石
    ROCKS = []
    x0, y0, x1, y1 = ISL
    cnt = 0
    y = y0 + 1.0
    while y < y1 - 1.0:
        x = x0 + 1.0
        while x < x1 - 1.0:
            xx, yy = x + random.uniform(-0.5, 0.5), y + random.uniform(-0.5, 0.5)
            rho, _, _ = isl_rho(xx, yy)
            if rho < 0.996:
                z, k = terrain(xx, yy)
                if k == 'land' and 1.0 < z < 40.0 and not blocked(xx, yy):
                    zx = ground(xx + 0.6, yy) - ground(xx - 0.6, yy)
                    zy = ground(xx, yy + 0.6) - ground(xx, yy - 0.6)
                    slope = math.hypot(zx, zy) / 1.2
                    # 密度：大斑块空地（林窗、草坡）+ 中尺度起伏 + 高处稀疏；朝南坡阔叶多，朝北坡松林密
                    clearing = smooth01((fbm(xx * 0.045 + 7, yy * 0.045 + 3, 3) - 0.60) / 0.12)
                    clearing *= 1.0 - smooth01((slope - 0.9) / 0.9)   # 林窗只留在缓坡上：陡坡朝着太阳的空地是一块刺眼的白
                    dens = (0.95 - 0.8 * clearing) * (0.8 + 0.4 * (fbm(xx * 0.12 + 2, yy * 0.12 + 4, 3) - 0.5))
                    if z > 14:
                        dens *= max(0.35, 1.0 - (z - 14) / 12.0)
                    south = zy < 0   # 地面向南降低 = 南坡
                    if slope < 3.4 and random.random() < (dens if slope < 2.2 else dens * 0.92):
                        aut = fbm(xx * 0.08 + 11, yy * 0.08 + 5, 3)
                        p_maple = 0.04 + 0.5 * smooth01((aut - 0.52) / 0.2)
                        p_gink = 0.03 + 0.4 * smooth01((fbm(xx * 0.07 + 23, yy * 0.07 + 17, 3) - 0.55) / 0.2)
                        rr = random.random()
                        if rr < p_maple:
                            kind = "maple"
                        elif rr < p_maple + p_gink:
                            kind = "ginkgo"
                        else:
                            p_pine = 0.35 if south else 0.75
                            p_pine += 0.2 if z > 8 else 0.0
                            kind = "pine" if random.random() < p_pine else "tree"
                        sz = random.uniform(1.0, 1.6) * (1.0 if z < 10 else 0.85) * (0.8 + 0.2 * (1 - clearing)) * (1.0 if slope < 2.2 else 0.9)
                        if slope >= 2.2:
                            kind = "pine"
                        plant(kind, xx, yy, sz)
                        cnt += 1
                        if slope > 1.0:
                            extra = math.sqrt(1.0 + slope * slope) - 1.0        # 坡面面积比水平投影多出的倍数
                            for _e in range(min(2, int(extra) + (1 if random.random() < extra - int(extra) else 0))):
                                ex, ey = xx + random.uniform(-0.45, 0.45), yy + random.uniform(-0.45, 0.45)
                                if not blocked(ex, ey) and ground(ex, ey) > 1.0:
                                    plant("pine" if slope >= 1.6 or random.random() < 0.6 else "tree", ex, ey, random.uniform(0.9, 1.3))
                                    cnt += 1
                    elif clearing > 0.55 and z > 3.0 and random.random() < 0.16:
                        ROCKS.append((xx, yy))
                    elif slope < 3.4 and random.random() < 0.45:      # 林窗：灌木丛为主，偶有小树
                        if random.random() < 0.85:
                            plant("bush", xx, yy, random.uniform(1.2, 2.2))
                        else:
                            plant(random.choice(["tree", "pine", "ginkgo"]), xx, yy, random.uniform(0.6, 0.9))
            x += 0.9
        y += 0.9
    # 林窗岩石（成堆的山岩）
    # 原来每块石头是一个压扁的小球，一堆石头就是一把圆球。旧的照原样走一遍（只为了随机数的消耗不变，几何丢掉），
    # 新的是有棱有面的石块：压扁的圆角方块随机削几刀，大小悬殊，半埋在地里；用自己的随机数
    mb = B("Muted")
    for (rx, ry) in ROCKS[:420]:
        gz = ground(rx, ry)
        for k in range(random.randint(2, 4)):
            r = random.uniform(0.25, 0.6)
            v, f = ico_lite(rx + random.uniform(-0.5, 0.5), ry + random.uniform(-0.5, 0.5), gz + r * 0.25, r, sub=1, squash=0.6, jit=0.25)
            mb.add(v, f, ROCK)
    b = B("HillRocks")
    rr_ = random.Random(5107)
    for (rx, ry) in ROCKS[:420]:
        big = rr_.uniform(0.45, 0.95)
        boulder(b, rx, ry, surface(rx, ry) + 0.1 * big, big, rr_.randrange(1 << 30))
        for k in range(rr_.randint(2, 5)):
            r = rr_.uniform(0.14, 0.42)
            a, dd = rr_.uniform(0, 6.28), big * 0.6 + r * 0.4 + rr_.uniform(0.0, 0.7)
            px, py = rx + dd * math.cos(a), ry + dd * math.sin(a)
            boulder(b, px, py, surface(px, py) + 0.12 * r, r, rr_.randrange(1 << 30))
    b.build()
    # 上山小径与山顶亭（西山、南屏山）
    for (pts, top) in ((([(-60.5, 5.5), (-63.5, 8.0), (-66.5, 6.5), (-69.0, 10.0), (-72.5, 8.5)], True)),
                       (([(-16.0, -62.0), (-20.0, -67.0), (-16.0, -72.0), (-10.0, -76.0), (-6.0, -80.0)], True)),
                       (([(13.5, 65.0), (15.5, 68.5), (12.5, 72.0), (16.0, 75.0)], False))):
        b = B("HillPath")
        P, L = polyline(pts)
        s = 0.0
        while s < L:
            x, y, dx, dy = P(s)
            x += 0.25 * math.sin(s * 1.7); y += 0.25 * math.cos(s * 1.3)
            rbox(b, x, y, ground(x, y) - 0.02, 0.55, 0.3, 0.08, STONE, math.atan2(dy, dx))
            keep(x, y, 0.35)
            s += 0.5
        if top:
            x, y, _, _ = P(L)
            pavilion_jn(b, x, y, 0.9, 0.8, n=6, z0=ground(x, y) + 0.05)
        b.build()
    print(f"[wl] hill rocks={min(len(ROCKS), 420)}")
    # 平地散树
    for i in range(1600):
        x, y = random.uniform(x0, x1), random.uniform(y0, y1)
        rho, _, _ = isl_rho(x, y)
        if rho > 0.98 or blocked(x, y):
            continue
        z, k = terrain(x, y)
        if k == 'land' and z < 1.0 and lake_depth(x, y) < -2 and random.random() < 0.6:
            plant(random.choice(["tree", "willow", "bush", "ginkgo", "maple"]), x, y, random.uniform(1.2, 1.7))
    # 平地成片的公园树林（香樟为主，夹银杏、枫、松）
    n_grove = 0
    for i in range(400):
        gx, gy = random.uniform(x0, x1), random.uniform(y0, y1)
        if isl_rho(gx, gy)[0] > 0.95:
            continue
        z, k = terrain(gx, gy)
        if k != 'land' or z > 1.2 or lake_depth(gx, gy) > -3.0:
            continue
        gr = random.uniform(2.0, 4.5)
        for j in range(random.randint(6, 14)):
            a = random.uniform(0, 6.28); rr = gr * math.sqrt(random.random())
            x, y = gx + rr * math.cos(a), gy + rr * math.sin(a)
            if blocked_r(x, y, 1.05) or isl_rho(x, y)[0] > 0.97 or ground(x, y) > 1.4 or lake_depth(x, y) > -1.5:
                continue
            plant(pick([("tree", 0.55), ("ginkgo", 0.13), ("maple", 0.08), ("willow", 0.12), ("pine", 0.12)]), x, y, random.uniform(1.2, 1.8))
        n_grove += 1
    print(f"[wl] groves={n_grove}")
    # 岸边与平地灌木
    for i in range(2500):
        x, y = random.uniform(x0, x1), random.uniform(y0, y1)
        if isl_rho(x, y)[0] > 0.97 or blocked(x, y):
            continue
        z, k = terrain(x, y)
        if k == 'land' and z < 2.5 and -14 < lake_depth(x, y) < -0.8 and random.random() < 0.7:
            plant("bush", x, y, random.uniform(0.9, 1.6))
    # ---- 外圈和城外的空草地：补成疏密不一的林带。
    # 平地上撒树的几处都把范围限在岛缘以内 5% 以外不种（怕树悬出切面），结果沿东岸、南岸的边缘留下一圈四五个单位宽的光草皮，
    # 城区东南角还有一大片什么都没有的草地。树干只要在岛缘以内就不会悬空，树冠探出一点没关系。
    # 放在所有种植之后，用自己的随机数状态；离已有的树、建筑和路太近的地方不种。
    st = random.getstate(); random.seed(8101)
    cell = {}
    for (px, py, o) in PLANT_REG:
        if o is not None:
            cell.setdefault((int(px // 1.5), int(py // 1.5)), []).append((px, py))
    def crowded(x, y, r):
        ci, cj = int(x // 1.5), int(y // 1.5)
        return any(math.hypot(x - px, y - py) < r for i in (-1, 0, 1) for j in (-1, 0, 1) for (px, py) in cell.get((ci + i, cj + j), ()))
    # 街区登记的避让范围是一个半径六七个单位的圆，把街区东边一直到岛缘的草地全挡住了：街区按实际的矩形算，别的照旧
    cset = set((round(c[0], 3), round(c[1], 3)) for c in CITY_RECTS)
    kz_ = [(kx, ky, kr * 1.25) for (kx, ky, kr) in KEEP if (round(kx, 3), round(ky, 3)) not in cset]
    def taken(x, y):
        if any(abs(x - c[0]) < c[2] + 0.45 and abs(y - c[1]) < c[3] + 0.45 for c in CITY_RECTS):
            return True
        return any(math.hypot(x - kx, y - ky) < kr for (kx, ky, kr) in kz_)
    n_rim = 0
    y = y0 + 0.7
    while y < y1 - 0.7:
        x = x0 + 0.7
        while x < x1 - 0.7:
            xx, yy = x + random.uniform(-0.4, 0.4), y + random.uniform(-0.4, 0.4)
            r1, r2, r3 = random.random(), random.random(), random.uniform(1.1, 1.8)
            rho = isl_rho(xx, yy)[0]
            x += 0.85
            if rho < 0.80 or rho > 0.972:
                continue
            z, k = terrain(xx, yy)
            if k != 'land' or z > 1.6 or lake_depth(xx, yy) > -3.0 or taken(xx, yy):
                continue
            clump = smooth01((fbm(xx * 0.085 + 31.0, yy * 0.085 + 17.0, 3) - 0.40) / 0.22)      # 一丛一丛的，丛与丛之间留出草地
            belt = smooth01((rho - 0.925) / 0.02)                                              # 贴着岛缘的一圈更密
            dens = (0.10 + 0.55 * clump) * (0.55 + 0.45 * belt) + 0.25 * belt
            if r1 > dens or crowded(xx, yy, 1.0):
                continue
            kind = pick([("tree", 0.46), ("ginkgo", 0.13), ("maple", 0.09), ("pine", 0.14), ("willow", 0.06), ("bush", 0.12)])
            plant(kind, xx, yy, r3 if kind != "bush" else 1.0 + 0.8 * r2)
            cell.setdefault((int(xx // 1.5), int(yy // 1.5)), []).append((xx, yy))
            n_rim += 1
        y += 0.85
    random.setstate(st)
    print(f"[wl] rim / open-lawn trees added: {n_rim}")
    clear_plants()
    print(f"[wl] hill trees={cnt}, plants total={N_PLANTS}")
    # 自检：禁区圆心落在水里的（岛上的不算）。应当只有集贤亭、码头、桥这些本来就在水上的东西
    wet = [(round(kx, 1), round(ky, 1), round(lake_depth(kx, ky), 1)) for (kx, ky, kr) in KEEP
           if kr >= 1.0 and lake_depth(kx, ky) > -0.3 and island_z(kx, ky) is None]
    print(f"[wl] keep zones centred in water: {wet}")
    # 自检：屋顶互相穿插的殿、亭；台基有角落在水里的
    ov = []
    for i in range(len(FOOT)):
        for j in range(i + 1, len(FOOT)):
            a, c = FOOT[i], FOOT[j]
            ox, oy = (a[3] + c[3]) - abs(a[1] - c[1]), (a[4] + c[4]) - abs(a[2] - c[2])
            if ox > 0.05 and oy > 0.05:
                ov.append((f"{a[0]}({a[1]:.1f},{a[2]:.1f})", f"{c[0]}({c[1]:.1f},{c[2]:.1f})", round(min(ox, oy), 2)))
    print(f"[wl] roofs overlapping ({len(ov)}): {ov}")
    wetp = []
    for (nm, cx_, cy_, rx_, ry_, px_, py_) in FOOT:
        wc = [(sx, sy) for sx in (-1, 1) for sy in (-1, 1)
              if lake_depth(cx_ + sx * px_, cy_ + sy * py_) > 0.3 and (island_z(cx_ + sx * px_, cy_ + sy * py_) or (0, 'water'))[1] != 'land']
        if wc:
            wetp.append((f"{nm}({cx_:.1f},{cy_:.1f})", len(wc)))
    print(f"[wl] platforms with corners in water ({len(wetp)}): {wetp}")

# ----------------------------------------------------------------------------- 相机 / 灯光 / 雾 / 背景
def setup_camera_lights():
    cam_data = bpy.data.cameras.new("Cam")
    cam_data.lens = 45
    cam_data.sensor_width = 36
    cam = bpy.data.objects.new("Camera", cam_data)
    COL.objects.link(cam)
    target = (-2.0, 2.0, -4.0)
    az = math.radians(34)
    dist = 300.0
    pitch = math.radians(35)
    hx, hy = math.sin(az), -math.cos(az)
    cam.location = (target[0] + hx * dist * math.cos(pitch), target[1] + hy * dist * math.cos(pitch),
                    target[2] + dist * math.sin(pitch))
    direction = mathutils.Vector(target) - cam.location
    cam.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    scene.camera = cam
    focus = bpy.data.objects.new("Focus", None)
    focus.location = (0.0, -6.0, 0.5)
    COL.objects.link(focus)
    cam_data.dof.use_dof = True
    cam_data.dof.focus_object = focus
    cam_data.dof.aperture_fstop = 1.1

    # 晨光：东北偏东、仰角 26°，偏暖
    sun_data = bpy.data.lights.new("Sun", 'SUN')
    sun_data.energy = 4.8
    sun_data.color = (1.0, 0.86, 0.70)
    sun_data.angle = math.radians(2.5)
    sun = bpy.data.objects.new("Sun", sun_data)
    COL.objects.link(sun)
    sun.rotation_euler = mathutils.Euler((math.radians(66), 0, math.radians(118)), 'XYZ')   # 仰角 24°，长影
    if "--sunonly" in argv:
        sun_data.energy = 1.6
    fill_data = bpy.data.lights.new("Fill", 'AREA')
    fill_data.energy = 330
    fill_data.size = 220
    fill_data.color = (0.78, 0.88, 1.0)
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
    hdr = os.path.normpath(os.path.join(HERE, "..", "assets", "polyhaven", "hdris", "kloppenheim_06_puresky_2k.hdr"))
    if os.path.exists(hdr) and "--nohdri" not in argv:
        # HDRI 天空提供环境光与水面倒影；把 HDRI 里的太阳转到主光方向（东北偏东，方位 28°）
        img = bpy.data.images.load(hdr, check_existing=True)
        u = hdri_sun_u(img)
        rot = (360.0 * u - 28.0) if u is not None else 0.0
        env = wnt.nodes.new("ShaderNodeTexEnvironment")
        env.image = img
        wtc = wnt.nodes.new("ShaderNodeTexCoord")
        wmp = wnt.nodes.new("ShaderNodeMapping")
        wmp.inputs["Rotation"].default_value = (0, 0, math.radians(rot))
        wnt.links.new(wtc.outputs["Generated"], wmp.inputs["Vector"])
        wnt.links.new(wmp.outputs["Vector"], env.inputs["Vector"])
        wnt.links.new(env.outputs["Color"], bg.inputs["Color"])
        bg.inputs["Strength"].default_value = 0.03 if "--sunonly" in argv else 0.25
        wlp = wnt.nodes.new("ShaderNodeLightPath")
        wst = wnt.nodes.new("ShaderNodeMapRange")
        wst.inputs["To Min"].default_value = 0.25
        wst.inputs["To Max"].default_value = float(arg("--skygloss", 0.34))
        wnt.links.new(wlp.outputs["Is Glossy Ray"], wst.inputs["Value"])
        if "--sunonly" not in argv:
            wnt.links.new(wst.outputs["Result"], bg.inputs["Strength"])
        print(f"[wl] hdri sun u={u} rot={rot:.1f}")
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
    rp = ramp(nt, [(0.0, (0.84, 0.89, 0.89)), (1.0, (0.93, 0.95, 0.94))])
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
        print("[wl] hdri sun search failed:", e)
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
        # 雾只留在岛面上：按岛缘的超椭圆把密度收到 0。雾箱是长方体，岛是圆角的，
        # 原来箱角伸出岛外，隔着山坳衬在背景上像一座灰白的“鬼楼”
        ix0, iy0, ix1, iy1 = ISL
        icx, icy, ihw, ihd = (ix0 + ix1) / 2, (iy0 + iy1) / 2, (ix1 - ix0) / 2, (iy1 - iy0) / 2
        def _axis(sock, c, hw):
            sub = nt.nodes.new("ShaderNodeMath"); sub.operation = 'SUBTRACT'
            nt.links.new(sock, sub.inputs[0]); sub.inputs[1].default_value = c
            ab = nt.nodes.new("ShaderNodeMath"); ab.operation = 'ABSOLUTE'
            nt.links.new(sub.outputs[0], ab.inputs[0])
            dv = nt.nodes.new("ShaderNodeMath"); dv.operation = 'DIVIDE'
            nt.links.new(ab.outputs[0], dv.inputs[0]); dv.inputs[1].default_value = hw
            pw = nt.nodes.new("ShaderNodeMath"); pw.operation = 'POWER'
            nt.links.new(dv.outputs[0], pw.inputs[0]); pw.inputs[1].default_value = 2.0 / E_SUP
            return pw.outputs[0]
        add = nt.nodes.new("ShaderNodeMath"); add.operation = 'ADD'
        nt.links.new(_axis(sep.outputs["X"], icx, ihw), add.inputs[0])
        nt.links.new(_axis(sep.outputs["Y"], icy, ihd), add.inputs[1])
        rho = nt.nodes.new("ShaderNodeMath"); rho.operation = 'POWER'
        nt.links.new(add.outputs[0], rho.inputs[0]); rho.inputs[1].default_value = E_SUP / 2.0
        edge = map_range(nt, rho.outputs[0], 1.0, 0.0, 0.90, 0.985)
        edge.node.clamp = True
        msk = nt.nodes.new("ShaderNodeMath"); msk.operation = 'MULTIPLY'
        nt.links.new(dens, msk.inputs[0]); nt.links.new(edge, msk.inputs[1])
        dens = msk.outputs[0]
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
    volume_box("LakeMist", -74, -75, -0.6, 66, 70, 1.8, 0.028, (0.92, 0.94, 0.95), 0.55, gradient=(-0.6, 1.8), noise_scale=0.035)
    # 西岸山脚雾带（山色空蒙）、北岸远景雾带：更高、更稀、斑块更大
    if "--nonewmist" in argv:
        return
    volume_box("HillMist", -100, -86, -0.3, -50, 84, 5.5, 0.013, (0.92, 0.94, 0.97), 0.3, gradient=(-0.3, 5.5), noise_scale=0.022)
    volume_box("NorthMist", -70, 48, -0.3, 60, 84, 4.0, 0.010, (0.92, 0.94, 0.97), 0.3, gradient=(-0.3, 4.0), noise_scale=0.025)

def setup_render():
    scene.render.engine = 'CYCLES'
    scene.cycles.device = 'CPU'
    scene.cycles.samples = SAMPLES
    scene.cycles.use_denoising = "--nodenoise" not in argv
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
    scene.cycles.transparent_max_bounces = 48   # 密林里 alpha 叶片层数多，太低会把树冠和树下算成黑色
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
    vs.exposure = 0.17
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
print(f"[wl] scene built in {time.time() - t0:.1f}s, objects={len(COL.objects)}")
if "--check" in argv:                  # 只建场景、看自检的几行日志，不渲染
    sys.stdout.flush()
    os._exit(0)
if WEB:
    # 网页版：导出 glb + scene.json（见 tools/diorama_export.py）；树木为实例数据，网页里用卡片树
    sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "tools")))
    import diorama_export as de
    def _vcol(mn, ob, co, nrm):
        if mn not in ("Terrain", "LakeBed", "EarthCut"):
            return None
        if co is None:
            return (1, 1, 1)
        if mn == "EarthCut":
            return de.strata(co.z)
        if mn == "LakeBed":
            return de.ramp([(0.0, (0.05, 0.20, 0.15)), (0.6, (0.20, 0.42, 0.28)), (1.0, (0.60, 0.60, 0.44))], (co.z + 1.8) / 1.7)
        f = de.smooth01((co.z - 0.9) / 2.5)
        hi = (0.42, 0.50, 0.40) if nrm.z < 0.45 else (0.45, 0.62, 0.42)
        lo = (1.0, 1.0, 0.85)
        return tuple(lo[i] + (hi[i] - lo[i]) * f for i in range(3))
    de.export_scene(arg("--export-glb", os.path.join(HERE, "web")), {"Backdrop", "Haze", "LakeMist", "HillMist", "NorthMist", "Wake"}, _vcol, uv_scale=1.0, extra={
        "title": "杭州西湖", "unit_m": 25,
        "camera": {"target": [-2, 2, -4], "az": 34, "dist": 300, "pitch": 35, "lens": 45, "min_dist": 80, "max_dist": 600},
        "sun": {"euler_deg": [66, 0, 118], "color": [1.0, 0.86, 0.70], "strength": 4.6},
        "backdrop": [[0.84, 0.89, 0.89], [0.93, 0.95, 0.94]],
        "water": ["LakeWater"], "bounds": list(ISL), "shadow_half": 110, "fog": [0.84, 0.92, 0.96],
        "hdri": "kloppenheim_06_puresky_1k.hdr",
        # 网页版的灯光和薄雾（查看器默认值见 src/diorama/Viewer.js 的 LIGHT）：成图有晨雾，雾从相机默认距离的 0.75 倍起
        "light": {"sun": 3.2, "hemi": 0.8, "env": 0.55, "exposure": 0.9, "fogNear": 0.75, "fogFar": 2.5},
        # 网页版的光照比成图亮：楼面不压色，向阳面是一片白（黄鹤楼的 Facade 同理）
        "mat": {"TowerWarm": {"tint": [0.55, 0.55, 0.55]}, "TowerBeige": {"tint": [0.6, 0.6, 0.6]}, "Balcony": {"tint": [0.55, 0.55, 0.55]},
                "TowerBrick": {"tint": [0.7, 0.7, 0.7]}, "TowerGrey": {"tint": [0.7, 0.7, 0.7]}, "TowerFrame": {"tint": [0.7, 0.7, 0.7]}},
        "plants": [q for q in PLANTS if q is not None], "plant_kinds": {k: len(v) for k, v in LIB_TREES.items()},
        "plant_src": {"peach": "willow", "maple": "tree", "ginkgo": "tree"},
        "plant_tint": {"peach": "rgba(245,150,175,0.72)", "maple": "rgba(160,62,28,0.66)", "ginkgo": "rgba(212,164,52,0.68)"}, "plant_billboard": True,
        "plant_light": {"sunGain": 0.66, "ambSky": [0.31, 0.36, 0.37], "ambGround": [0.127, 0.15, 0.115], "sat": 0.6, "ao": 0.45}})
    print(f"[wl] web export done in {time.time() - t0:.1f}s, plants={len(PLANTS)}")
else:
    setup_mist()
    setup_render()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    if SAVE_BLEND:
        bpy.ops.wm.save_as_mainfile(filepath=os.path.splitext(OUT)[0] + ".blend")
    t1 = time.time()
    bpy.ops.render.render(write_still=True)
    print(f"[wl] rendered {OUT} in {time.time() - t1:.1f}s ({PCT}% / {SAMPLES} spp)")