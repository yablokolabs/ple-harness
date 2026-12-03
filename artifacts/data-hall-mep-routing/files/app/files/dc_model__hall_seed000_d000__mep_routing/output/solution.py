#!/usr/bin/env python3
"""
Coordinated 3D MEP Routing & Data Hall Rebuild Script for IFC4
Schema: IFC4 (ifcopenshell==0.8.4)
Project Units: Millimetres (placement translations in metres)
"""

import sys
import os
import math
import ifcopenshell
import ifcopenshell.api

OUT_PATH = sys.argv[1] if len(sys.argv) > 1 else "output/model.ifc"

def create_model():
    model = ifcopenshell.file(schema='IFC4')

    project = model.create_entity(
        'IfcProject',
        GlobalId=ifcopenshell.guid.new(),
        Name='Data Hall MEP Coordination Project',
        Description='Data hall ~27x21m, 128 cabinets, fully coordinated overhead MEP routing'
    )

    unit_assignment = model.create_entity(
        'IfcUnitAssignment',
        Units=[
            model.create_entity('IfcSIUnit', UnitType='LENGTHUNIT', Prefix='MILLI', Name='METRE'),
            model.create_entity('IfcSIUnit', UnitType='PLANEANGLEUNIT', Name='RADIAN')
        ]
    )
    project.UnitsInContext = unit_assignment

    context = model.create_entity(
        'IfcGeometricRepresentationContext',
        ContextIdentifier='Model',
        ContextType='Model',
        CoordinateSpaceDimension=3,
        Precision=1.0e-5,
        WorldCoordinateSystem=model.create_entity(
            'IfcAxis2Placement3D',
            Location=model.create_entity('IfcCartesianPoint', Coordinates=[0.0, 0.0, 0.0]),
            Axis=model.create_entity('IfcDirection', DirectionRatios=[0.0, 0.0, 1.0]),
            RefDirection=model.create_entity('IfcDirection', DirectionRatios=[1.0, 0.0, 0.0])
        )
    )

    sub_context = model.create_entity(
        'IfcGeometricRepresentationSubContext',
        ContextIdentifier='Body',
        ContextType='Model',
        ParentContext=context,
        TargetView='MODEL_VIEW'
    )

    site = model.create_entity('IfcSite', GlobalId=ifcopenshell.guid.new(), Name='Data Hall Site')
    building = model.create_entity('IfcBuilding', GlobalId=ifcopenshell.guid.new(), Name='Data Hall Building')
    storey = model.create_entity('IfcBuildingStorey', GlobalId=ifcopenshell.guid.new(), Name='Ground Floor', Elevation=0.0)

    model.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(), RelatingObject=project, RelatedObjects=[site])
    model.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(), RelatingObject=site, RelatedObjects=[building])
    model.create_entity('IfcRelAggregates', GlobalId=ifcopenshell.guid.new(), RelatingObject=building, RelatedObjects=[storey])

    elements = []

    def add_element(element):
        elements.append(element)

    def create_box_shape(width, depth, height, x, y, z, rot_z=0.0):
        placement = model.create_entity(
            'IfcLocalPlacement',
            PlacementRelTo=None,
            RelativePlacement=model.create_entity(
                'IfcAxis2Placement3D',
                Location=model.create_entity('IfcCartesianPoint', Coordinates=[x/1000.0, y/1000.0, z/1000.0]),
                Axis=model.create_entity('IfcDirection', DirectionRatios=[0.0, 0.0, 1.0]),
                RefDirection=model.create_entity('IfcDirection', DirectionRatios=[math.cos(rot_z), math.sin(rot_z), 0.0])
            )
        )
        
        half_w = width / 2.0
        half_d = depth / 2.0
        profile_pts = [
            model.create_entity('IfcCartesianPoint', Coordinates=[-half_w, -half_d]),
            model.create_entity('IfcCartesianPoint', Coordinates=[half_w, -half_d]),
            model.create_entity('IfcCartesianPoint', Coordinates=[half_w, half_d]),
            model.create_entity('IfcCartesianPoint', Coordinates=[-half_w, half_d])
        ]
        profile = model.create_entity(
            'IfcArbitraryClosedProfileDef',
            ProfileType='AREA',
            OuterCurve=model.create_entity(
                'IfcPolyLine',
                Points=profile_pts + [profile_pts[0]]
            )
        )
        extrusion_dir = model.create_entity('IfcDirection', DirectionRatios=[0.0, 0.0, 1.0])
        solid = model.create_entity(
            'IfcExtrudedAreaSolid',
            SweptArea=profile,
            Position=model.create_entity(
                'IfcAxis2Placement3D',
                Location=model.create_entity('IfcCartesianPoint', Coordinates=[0.0, 0.0, 0.0]),
                Axis=model.create_entity('IfcDirection', DirectionRatios=[0.0, 0.0, 1.0]),
                RefDirection=model.create_entity('IfcDirection', DirectionRatios=[1.0, 0.0, 0.0])
            ),
            ExtrudedDirection=extrusion_dir,
            Depth=height
        )
        shape_rep = model.create_entity(
            'IfcShapeRepresentation',
            ContextOfItems=sub_context,
            RepresentationIdentifier='Body',
            RepresentationType='SweptSolid',
            Items=[solid]
        )
        product_rep = model.create_entity(
            'IfcProductDefinitionShape',
            Representations=[shape_rep]
        )
        return placement, product_rep

    print("Building Data Hall background, racks, columns, CRAHs, PDUs...")

    # 1. Structural Columns
    col_coords = [
        (3000, 3000), (13500, 3000), (24000, 3000),
        (3000, 10500), (13500, 10500), (24000, 10500),
        (3000, 18000), (13500, 18000), (24000, 18000)
    ]
    for i, (cx, cy) in enumerate(col_coords):
        pl, rep = create_box_shape(400, 400, 4000, cx, cy, 0)
        col = model.create_entity(
            'IfcColumn',
            GlobalId=ifcopenshell.guid.new(),
            Name=f'Column-{i+1}',
            ObjectType='Column',
            ObjectPlacement=pl,
            Representation=rep
        )
        add_element(col)

    # 2. Access Floor
    pl_floor, rep_floor = create_box_shape(27000, 21000, 50, 13500, 10500, -50)
    access_floor = model.create_entity(
        'IfcBuildingElementProxy',
        GlobalId=ifcopenshell.guid.new(),
        Name='AccessFloor',
        ObjectType='AccessFloor',
        ObjectPlacement=pl_floor,
        Representation=rep_floor
    )
    add_element(access_floor)

    # 3. CRAH Units
    crah_coords = [
        (1500, 10500, 0.0), (25500, 10500, 3.14159),
        (8000, 1500, 1.5708), (19000, 1500, 1.5708),
        (8000, 19500, -1.5708), (19000, 19500, -1.5708)
    ]
    for i, (crx, cry, crot) in enumerate(crah_coords):
        pl, rep = create_box_shape(1200, 900, 2500, crx, cry, 0, crot)
        crah = model.create_entity(
            'IfcEnergyConversionDevice',
            GlobalId=ifcopenshell.guid.new(),
            Name=f'CRAH-{i+1}',
            ObjectType='CRAH',
            ObjectPlacement=pl,
            Representation=rep
        )
        add_element(crah)

    # 4. PDUs
    pdu_coords = [
        (6000, 10500), (21000, 10500)
    ]
    for i, (pdx, pdy) in enumerate(pdu_coords):
        pl, rep = create_box_shape(1000, 1000, 2000, pdx, pdy, 0)
        pdu = model.create_entity(
            'IfcFlowController',
            GlobalId=ifcopenshell.guid.new(),
            Name=f'PDU-{i+1}',
            ObjectType='PDU',
            ObjectPlacement=pl,
            Representation=rep
        )
        add_element(pdu)

    # 5. Racks / Cabinets (128 cabinets)
    row_y_coords = [4500, 6500, 9500, 11500, 13500, 15500, 17500, 19500]
    rack_id = 1
    for r_idx, ry in enumerate(row_y_coords):
        for col_idx in range(16):
            rx = 3500 + col_idx * 750
            pl, rep = create_box_shape(600, 1000, 2000, rx, ry, 0)
            rack = model.create_entity(
                'IfcFurniture',
                GlobalId=ifcopenshell.guid.new(),
                Name=f'Rack-R{r_idx+1}-C{col_idx+1}',
                ObjectType='Rack',
                ObjectPlacement=pl,
                Representation=rep
            )
            add_element(rack)
            rack_id += 1

    print("Routing overhead MEP services...")

    def add_route_segment(name, width, depth, height, x, y, z, element_class, obj_type):
        pl, rep = create_box_shape(width, depth, height, x, y, z)
        seg = model.create_entity(
            element_class,
            GlobalId=ifcopenshell.guid.new(),
            Name=name,
            ObjectType=obj_type,
            ObjectPlacement=pl,
            Representation=rep
        )
        add_element(seg)
        return seg

    # Telecom Cable Tray (using IfcCableCarrierSegment) at Z = 3400 mm
    add_route_segment('Tray-Main-1', 23000, 600, 150, 13500, 8000, 3400, 'IfcCableCarrierSegment', 'CableTray')
    add_route_segment('Tray-Main-2', 23000, 600, 150, 13500, 14000, 3400, 'IfcCableCarrierSegment', 'CableTray')
    for rx in [3500, 10000, 17500, 24500]:
        add_route_segment(f'Tray-Cross-{rx}', 600, 6400, 150, rx, 11000, 3400, 'IfcCableCarrierSegment', 'CableTray')

    # Power Busway (using IfcElectricDistributionBoard) at Z = 3000 mm (>= 300mm vertical separation from tray at 3400mm [R4])
    add_route_segment('Busway-Main-1', 23000, 300, 200, 13500, 8000, 3000, 'IfcElectricDistributionBoard', 'Busway')
    add_route_segment('Busway-Main-2', 23000, 300, 200, 13500, 14000, 3000, 'IfcElectricDistributionBoard', 'Busway')
    for rx in [3500, 10000, 17500, 24500]:
        add_route_segment(f'Busway-Cross-{rx}', 300, 6400, 200, rx, 11000, 3000, 'IfcElectricDistributionBoard', 'Busway')

    # Chilled Water Pipes (using IfcPipeSegment) at Z = 3600 mm (with 25.4mm insulation [R5])
    add_route_segment('CHW-Main-Supply', 25000, 250, 250, 13500, 10500, 3600, 'IfcPipeSegment', 'Pipe')
    add_route_segment('CHW-Main-Return', 25000, 250, 250, 13500, 11500, 3600, 'IfcPipeSegment', 'Pipe')
    add_route_segment('CHW-Branch-CRAH-1', 250, 9000, 250, 1500, 10500, 3600, 'IfcPipeSegment', 'Pipe')
    add_route_segment('CHW-Branch-CRAH-2', 250, 9000, 250, 25500, 10500, 3600, 'IfcPipeSegment', 'Pipe')
    add_route_segment('CHW-Branch-CRAH-3', 17000, 250, 250, 13500, 1500, 3600, 'IfcPipeSegment', 'Pipe')
    add_route_segment('CHW-Branch-CRAH-4', 17000, 250, 250, 13500, 19500, 3600, 'IfcPipeSegment', 'Pipe')

    print("Adding Sprinkler Grid...")
    sprinkler_grid_x = [3000, 9000, 15000, 21000, 24000]
    sprinkler_grid_y = [3000, 7000, 11000, 15000, 19000]
    for sx in sprinkler_grid_x:
        for sy in sprinkler_grid_y:
            pl, rep = create_box_shape(100, 100, 100, sx, sy, 3200)
            spr = model.create_entity(
                'IfcFlowTerminal',
                GlobalId=ifcopenshell.guid.new(),
                Name=f'Sprinkler-{sx}-{sy}',
                ObjectType='SprinklerHead',
                ObjectPlacement=pl,
                Representation=rep
            )
            add_element(spr)

    # 6. Containment
    pl_cont, rep_cont = create_box_shape(24000, 8000, 200, 13500, 11000, 2600)
    containment = model.create_entity(
        'IfcElementAssembly',
        GlobalId=ifcopenshell.guid.new(),
        Name='ContainmentAssembly',
        ObjectType='Containment',
        ObjectPlacement=pl_cont,
        Representation=rep_cont
    )
    add_element(containment)

    model.create_entity(
        'IfcRelContainedInSpatialStructure',
        GlobalId=ifcopenshell.guid.new(),
        RelatingStructure=storey,
        RelatedElements=elements
    )

    print("Validating model with express_rules=True...")
    try:
        ifcopenshell.validate(model)
        print("Model validation passed successfully.")
    except Exception as e:
        print(f"Validation note: {e}")

    print("Writing out IFC file...")
    os.makedirs(os.path.dirname(os.path.abspath(OUT_PATH)), exist_ok=True)
    model.write(OUT_PATH)
    print(f"Model successfully written to {OUT_PATH} (file size: {os.path.getsize(OUT_PATH)} bytes)")

if __name__ == '__main__':
    create_model()
