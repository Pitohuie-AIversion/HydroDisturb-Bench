"""Build and stage the Santos CFD-02 case using the COMSOL 6.4 Java API.

Use a fresh output directory per run. The pilot is deliberately too coarse
for physics acceptance. No solver is launched by the build command.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import shutil
from pathlib import Path

import numpy as np

if __package__:
    from . import santos_checks as checks
    from . import santos_export as export
else:
    import santos_checks as checks
    import santos_export as export

_HANDLES = []
PARAMETERS = "01_CFD02_parameters.txt"
STL = "03_CFD02_GMM_V1_m.stl"
FROZEN = {
    PARAMETERS: "11db46d4ab775b4fbcc0a9dacb4470c783757f7fe1a080149e5286037a73e54d",
    STL: "8377e2361beeb90bae79350028cc9c979979c90cfcadd99fb35f151b4837da93",
}


def start_client(cores):
    import mph
    from mph.discovery import backend

    root = backend("6.4")["root"]
    if os.name == "nt":
        import ctypes
        import sys

        for path in [Path(sys.base_prefix), root/"bin/win64", root/"lib/win64",
                     root/"java/win64/jre/bin"]:
            _HANDLES.append(os.add_dll_directory(str(path)))
        if not ctypes.windll.kernel32.SetDefaultDllDirectories(0x1000):
            raise OSError("Cannot register COMSOL libraries")
    mph.option("session", "stand-alone")
    client = mph.start(cores=cores, version="6.4")
    client.java.setDefaultGeometryKernel("comsol")
    return client


def strings(seq):
    from jpype import JArray, JString
    return JArray(JString)(seq)


def ints(seq):
    from jpype import JArray, JInt
    return JArray(JInt)(seq)


def put(path, data):
    with Path(path).open("x", encoding="utf-8") as fp:
        json.dump(data, fp, indent=2, ensure_ascii=False, allow_nan=False)


def verify_files(folder):
    for name, expected in FROZEN.items():
        if hashlib.sha256((folder/name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"CFD-02 V1.1 source changed: {name}")


def parameters(j, folder, variant, first_um):
    verify_files(folder)
    par=j.param()
    for line in (folder/PARAMETERS).read_text(encoding="utf-8-sig").splitlines():
        par.set(*line.split())
    if variant == "expanded":
        for key, value in zip(("bg_Lx","bg_Ly","bg_Lz"),(84,36,21.6)):
            par.set(key, f"{value}[m]")
    par.set("mesh_factor","0.75" if variant=="fine" else "1")
    par.set("step_limit","bg_dtcheck" if variant=="half" else "bg_dtmax")
    par.set("first_h",f"{first_um}[um]")
    par.set("pilot_mesh","1" if variant=="pilot" else "0")
    par.set("tau_est","bg_U*sqrt(0.0592*bg_Re^(-0.2)/2)")
    par.set("y_est","first_h*tau_est/bg_nu")
    return {k:float(par.evaluate(k)) for k in par.varnames()}


def inspect_geometry(g, xyz):
    if g.getNDomains()!=1 or g.getNBoundaries()!=7:
        raise ValueError("Unexpected water topology")
    m=g.measureFinal()
    m.selection().geom(3)
    m.selection().all()
    volume=float(m.getVolume())
    removed=float(np.prod(xyz)-volume)
    if abs(removed-1.04378207447)>0.005:
        raise ValueError(f"Unexpected volume removed {removed}")
    ids={"slip":[]}
    info={}
    x,y,z=xyz
    for i in range(1,8):
        m.selection().geom(2)
        m.selection().set(ints([i]))
        box=np.array(m.getBoundingBox(),dtype=float)
        info[i]={"bounds_m":box.tolist(),"area_m2":float(m.getArea())}
        if np.allclose(box[:2],-x/2): key="in"
        elif np.allclose(box[:2],x/2): key="out"
        elif np.allclose(box[4:],0,atol=1e-7): key="bed"
        elif any(np.allclose(box[2:4],q) for q in (-y/2,y/2)) or np.allclose(box[4:],z):
            ids["slip"].append(i)
            continue
        elif np.allclose(box,[-.364061,.364061,-1.720212,1.720212,0,.536061],atol=.001):
            key="pipe"
        else:
            raise ValueError(f"Unclassified face {i}: {box}")
        if key in ids: raise ValueError(f"Duplicate {key} face")
        ids[key]=i
    if len(ids["slip"])!=3 or len(ids)!=5:
        raise ValueError("Missing exterior face")
    footprint=x*y-info[ids["bed"]]["area_m2"]
    if abs(footprint-2.0389805339)>.01:
        raise ValueError("Bed contact mismatch")
    return dict(ids=ids,faces=info,water_m3=volume,removed_m3=removed,footprint_m2=footprint)


def geometry(c, folder, params):
    c.geom().create('geom1',3)
    g=c.geom("geom1")
    g.geomRep("comsol")
    g.lengthUnit("m")
    imp=g.create("imp1","Import")
    imp.set("filename",str((folder/STL).resolve()))
    imp.set("simplifymesh","off")
    imp.set("formsolid","on")
    g.run()
    if g.getNDomains()!=1 or g.getNBoundaries()!=1:
        raise ValueError("STL did not form a single closed solid")
    bbox=list(g.getBoundingBox())
    if not np.allclose(bbox,[-.3640613,.3640613,-1.72021234,1.72021234,-.19206129,.53606129],atol=1e-6):
        raise ValueError("Invalid imported metre scale")
    box=g.create("water","Block")
    box.set("size",strings(["bg_Lx","bg_Ly","bg_Lz"]))
    box.set("pos",strings(["bg_x0","bg_y0","bg_z0"]))
    diff=g.create("fluid","Difference")
    diff.selection("input").set(strings(["water"]))
    diff.selection("input2").set(strings(["imp1"]))
    g.run()
    return dict(import_bounds_m=bbox,**inspect_geometry(g,[params["bg_L"+k] for k in "xyz"]))


def physics(c,ids):
    c.physics().create("spf","TurbulentFlowSST","geom1")
    p=c.physics("spf")
    mat=c.material().create("water","Common")
    mat.propertyGroup("def").set("density","bg_rho")
    mat.propertyGroup("def").set("dynamicviscosity","bg_mu")
    for k in ("rho","mu"):
        p.feature("fp1").set(k+"_mat","userdef")
        p.feature("fp1").set(k,"bg_"+k)
    p.create("inl","InletBoundary",2)
    inlet=p.feature("inl")
    inlet.selection().set(ints([ids["in"]]))
    inlet.set("ComponentWise","VelocityFieldComponentWise")
    inlet.set("u0",strings(["bg_ux","bg_uy","bg_uz"]))
    for k,v in [("IT","bg_I"),("LT","bg_lt")]:
        inlet.set(k+"_list","user_defined")
        inlet.set(k,v)
    p.create("out","OutletBoundary",2)
    p.feature("out").selection().set(ints([ids["out"]]))
    p.feature("out").set("p0","bg_pout")
    p.create("free","WallBC",2)
    p.feature("free").selection().set(ints(ids["slip"]))
    p.feature("free").set("BoundaryCondition","Slip")
    init=p.feature("init1")
    init.set("u",strings(["bg_ux","bg_uy","bg_uz"]))
    init.set("k","1.5*(bg_U*bg_I)^2")
    init.set("om","sqrt(1.5)*bg_U*bg_I/(0.09^0.25*bg_lt)")
    return p


def mesh_spec(c, ids, pilot):
    mesh=c.mesh().create("mesh1")
    s=mesh.feature("size")
    s.set("custom","on")
    for k,v in dict(hmax="9[m]" if pilot else "bg_hfar",
                  hmin="0.06[m]" if pilot else "0.003[m]*mesh_factor",
                  hgrad="1.75" if pilot else "1.3",hcurve="0.65" if pilot else "0.35",
                  hnarrow="0.5").items(): s.set(k,v)
    loc=mesh.create("loc","SizeExpression")
    loc.label("Near wake with one grid cell of padding")
    loc.set("gridtype","cellsize")
    loc.set("cellsize","0.75[m]" if pilot else "0.25[m]")
    expr=("if(x>=-0.5[m]&&x<=5.5[m]&&abs(y)<=2.5[m]&&z<=1.8[m],0.7[m],9[m])"
          if pilot else
          "if(abs(x)<=0.7[m]&&abs(y)<=2.1[m]&&z<0.9[m]&&(abs(y)>=1.1[m]||z<=0.3[m]),"
          "mesh_factor*bg_hend,if(x>=-0.3[m]&&x<=5.5[m]&&abs(y)<=2.5[m]&&z<=1.8[m],"
          "mesh_factor*bg_hwake,bg_hfar))")
    loc.set("sizeexpr",expr)
    wall=mesh.create("wall","Size")
    wall.selection().geom(2)
    wall.selection().set(ints([ids["pipe"]]))
    wall.set("custom","on")
    wall.set("hmaxactive","on")
    wall.set("hmax","0.19[m]" if pilot else "bg_hwall*mesh_factor")
    mesh.create("tet","FreeTet")
    bl=mesh.create("bl1","BndLayer")
    bp=bl.create("blp1","BndLayerProp")
    bp.selection().set(ints([ids["pipe"],ids["bed"]]))
    bp.set("blnlayers","2" if pilot else "bg_layers")
    bp.set("blstretch","bg_growth")
    bp.set("inittype","blhmin")
    bp.set("blhmin","first_h")
    return mesh


def mesh_stats(mesh):
    if not mesh.isComplete() or mesh.getNumElem("prism")<=0 or mesh.getMinQuality()<=0:
        raise ValueError("Incomplete or invalid volume mesh")
    return dict(elements=mesh.getNumElem(),vertices=mesh.getNumVertex(),
                prisms=mesh.getNumElem("prism"),tetrahedra=mesh.getNumElem("tet"),
                minimum_quality=mesh.getMinQuality(),mean_quality=mesh.getMeanQuality())


def evaluate(j, dataset, typ, faces, expressions):
    nodes=j.result().numerical()
    node=nodes.create("sampleWalls",typ)
    try:
        node.set("data",dataset)
        node.selection().set(ints(faces))
        node.set("expr",strings(expressions))
        values=np.array(node.getReal(),dtype=float)
        if not np.isfinite(values).all(): raise ValueError("Nonfinite wall or flux data")
        return values
    finally:
        nodes.remove("sampleWalls")


def studies(j):
    j.study().create("s0")
    steady=j.study("s0")
    steady.label("01 Wall distance and stationary SST")
    steady.create("wall","WallDistanceInitialization")
    steady.create("stat","Stationary")
    steady.feature("stat").set("stol","1e-5")
    j.study().create("s1")
    transient=j.study("s1")
    transient.label("02 URANS SST | first interval")
    transient.create("time","Transient")
    ts=transient.feature("time")
    for key,value in dict(tlist="range(0,bg_dt,bg_warm)",usertol="on",rtol="5e-4",
                          useinitsol="on",initmethod="sol",initstudy="s0",solnum="last",
                          usesol="on",notsolmethod="sol",notstudy="s0",notsolnum="last").items():
        ts.set(key,value)


def one_feature(node, kind):
    matches=[node.feature(k) for k in node.feature().tags()
             if node.feature(k).getType()==kind]
    if len(matches)!=1:
        raise ValueError(f"Expected one {kind} in {node.tag()}")
    return matches[0]


def sequence(j,kind):
    hits=[j.sol(k) for k in j.sol().tags()
          if any(j.sol(k).feature(f).getType()==kind for f in j.sol(k).feature().tags())]
    if len(hits)!=1:
        raise ValueError(f"Expected one solver sequence for {kind}")
    return hits[0]


def dataset_for(j,solver):
    datasets=j.result().dataset()
    for tag in datasets.tags():
        ds=j.result().dataset(tag)
        if ds.getType()=="Solution" and str(ds.getString("solution"))==str(solver.tag()):
            return str(tag)
    raise ValueError("No dataset for native solver")


def tune(ss, tlist, restart):
    t=one_feature(ss,"Time")
    for k,v in dict(tlist=tlist,timemethod="bdf",maxstepconstraintbdf="const",
                    maxstepbdf="step_limit",maxorder="2",tstepsbdf="free",rtol="5e-4",
                    initialstepbdfactive="on", initialstepbdf="0.002[s]",
                    consistent="off" if restart else "bweuler",estrat="exclude").items():
        t.set(k,v)
    se=one_feature(t,"Segregated")
    se.set("ntolfact","0.01")
    se.set("maxsegiter","15")
    return {k:str(t.getString(k)) for k in ("tlist","timemethod","rtol","maxstepconstraintbdf",
            "maxstepbdf","maxorder","tstepsbdf","consistent")} | {"ntolfact":str(se.getString("ntolfact"))}
