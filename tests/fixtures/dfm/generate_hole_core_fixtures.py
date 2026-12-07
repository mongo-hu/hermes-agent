"""Regenerate fixed core STEP fixtures using a PythonOCC-enabled environment."""
from pathlib import Path
import math

from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
from OCC.Core.BRepOffsetAPI import BRepOffsetAPI_ThruSections
from OCC.Core.gp import gp_Pnt, gp_Ax2, gp_Dir, gp_Vec, gp_Elips
from OCC.Core.STEPControl import STEPControl_Writer, STEPControl_AsIs


def main():
    folder = Path(__file__).resolve().parent / "step"
    folder.mkdir(exist_ok=True)
    for kind in ("round", "slot"):
        for through in (False, True):
            height = 4 if through else 8 if kind == "round" else 10
            stock = BRepPrimAPI_MakeBox(20, 20, height).Shape()
            z = -1 if through else 2
            if kind == "round":
                diameter = 1.2 if through else .6
                tool = BRepPrimAPI_MakeCylinder(
                    gp_Ax2(gp_Pnt(10, 10, z), gp_Dir(0, 0, 1)), diameter / 2, 20
                ).Shape()
            else:
                tool = BRepPrimAPI_MakeBox(gp_Pnt(8, 6, z), 1.2, 8, 20).Shape()
            shape = BRepAlgoAPI_Cut(stock, tool).Shape()
            target = folder / f"hole_core_{kind}_{'through' if through else 'blind'}.step"
            writer = STEPControl_Writer()
            writer.Transfer(shape, STEPControl_AsIs)
            if writer.Write(str(target)) != 1:
                raise RuntimeError(f"STEP write failed: {target}")
            print(target.name)
    section_fixtures(folder)


def section_fixtures(folder):
    def wire(points, z):
        polygon = BRepBuilderAPI_MakePolygon()
        for x, y in points: polygon.Add(gp_Pnt(x, y, z))
        polygon.Close()
        return polygon.Wire()

    def rectangle(width):
        return [(15-width/2, 10), (15+width/2, 10), (15+width/2, 20), (15-width/2, 20)]

    for name in ("hexagon", "star", "l_shape", "draft", "reverse_draft", "ellipse"):
        if name == "ellipse":
            edge = BRepBuilderAPI_MakeEdge(gp_Elips(gp_Ax2(gp_Pnt(15,15,2),gp_Dir(0,0,1)),4.,.6)).Edge()
            tool = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(edge).Wire()).Face(),gp_Vec(0,0,20)).Shape()
        elif name in ("draft", "reverse_draft"):
            loft = BRepOffsetAPI_ThruSections(True, True)
            loft.AddWire(wire(rectangle(3 if name == "reverse_draft" else 1), 2))
            if name == "reverse_draft": loft.AddWire(wire(rectangle(.6), 6))
            loft.AddWire(wire(rectangle(4), 12))
            loft.Build()
            tool = loft.Shape()
        else:
            if name == "l_shape":
                points = [(8,8), (18,8), (18,9.2), (9.2,9.2), (9.2,18), (8,18)]
            else:
                count = 10 if name == "star" else 6
                points = [(15+(2 if name == "star" and i%2 else 5)*math.cos(2*math.pi*i/count),
                           15+(2 if name == "star" and i%2 else 5)*math.sin(2*math.pi*i/count))
                          for i in range(count)]
            tool = BRepPrimAPI_MakePrism(BRepBuilderAPI_MakeFace(wire(points, 2)).Face(), gp_Vec(0,0,20)).Shape()
        shape = BRepAlgoAPI_Cut(BRepPrimAPI_MakeBox(30,30,10).Shape(), tool).Shape()
        target = folder / f"hole_core_{name}.step"
        writer = STEPControl_Writer()
        writer.Transfer(shape, STEPControl_AsIs)
        if writer.Write(str(target)) != 1: raise RuntimeError(f"STEP write failed: {target}")
        print(target.name)


if __name__ == "__main__":
    main()
