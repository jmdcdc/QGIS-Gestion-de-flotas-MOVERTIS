# -*- coding: utf-8 -*-
"""
Procesamiento de trazas GPS: genera líneas por vehículo y puntos de paradas.
Compatible con QGIS 3.40.14 y 3.44.10
"""

from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterCrs,
    QgsFeature,
    QgsGeometry,
    QgsPointXY,
    QgsFields,
    QgsField,
    QgsWkbTypes,
    QgsCoordinateTransform,
    QgsCoordinateReferenceSystem,
    QgsProject,
    QgsFeatureSink,
    QgsProcessingException
)
from PyQt5.QtCore import QVariant
from collections import defaultdict


class ProcesarTrazasGPS(QgsProcessingAlgorithm):

    INPUT = "INPUT"
    CRS_TARGET = "CRS_TARGET"
    DISTANCIA_MAX = "DISTANCIA_MAX"
    TIEMPO_MAX = "TIEMPO_MAX"
    DURACION_MIN = "DURACION_MIN"
    OUTPUT_LINES = "OUTPUT_LINES"
    OUTPUT_STOPS = "OUTPUT_STOPS"

    # ---------------------------------------------------------
    # Conversión segura de fechas
    # ---------------------------------------------------------
    def _formatear_fecha(self, valor):
        try:
            if hasattr(valor, "toString"):
                return valor.toString("yyyy-MM-dd HH:mm:ss")
        except:
            pass
        return str(valor)

    # ---------------------------------------------------------
    def initAlgorithm(self, config=None):

        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.INPUT,
                "Capa de puntos GPS",
                [QgsProcessing.TypeVectorPoint]
            )
        )

        self.addParameter(
            QgsProcessingParameterCrs(
                self.CRS_TARGET,
                "CRS destino",
                defaultValue="EPSG:25830"
            )
        )

        self.addParameter(
            QgsProcessingParameterNumber(
                self.DISTANCIA_MAX,
                "Distancia máxima entre puntos para considerar parada (m)",
                QgsProcessingParameterNumber.Double,
                defaultValue=10.0
            )
        )

        self.addParameter(
            QgsProcessingParameterNumber(
                self.TIEMPO_MAX,
                "Tiempo máximo entre registros consecutivos (ms)",
                QgsProcessingParameterNumber.Integer,
                defaultValue=300000   # 5 minutos
            )
        )

        self.addParameter(
            QgsProcessingParameterNumber(
                self.DURACION_MIN,
                "Duración mínima de parada (minutos)",
                QgsProcessingParameterNumber.Double,
                defaultValue=3.0      # 3 minutos
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT_LINES,
                "Líneas por vehículo",
                QgsProcessing.TypeVectorLine
            )
        )

        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT_STOPS,
                "Puntos de paradas",
                QgsProcessing.TypeVectorPoint
            )
        )

    # ---------------------------------------------------------
    def processAlgorithm(self, parameters, context, feedback):

        layer = self.parameterAsSource(parameters, self.INPUT, context)
        target_crs = self.parameterAsCrs(parameters, self.CRS_TARGET, context)
        dist_max = self.parameterAsDouble(parameters, self.DISTANCIA_MAX, context)
        tiempo_max = self.parameterAsInt(parameters, self.TIEMPO_MAX, context)
        dur_min = self.parameterAsDouble(parameters, self.DURACION_MIN, context)

        if layer is None:
            raise QgsProcessingException("No se pudo leer la capa de entrada.")

        source_crs = layer.sourceCrs()
        transform = QgsCoordinateTransform(source_crs, target_crs, QgsProject.instance())

        # Campos de líneas
        fields_lines = QgsFields()
        fields_lines.append(QgsField("unit", QVariant.String))
        fields_lines.append(QgsField("t_start", QVariant.LongLong))
        fields_lines.append(QgsField("txt_start", QVariant.String))
        fields_lines.append(QgsField("t_end", QVariant.LongLong))
        fields_lines.append(QgsField("txt_end", QVariant.String))

        # Campos de paradas
        fields_stops = QgsFields()
        fields_stops.append(QgsField("unit", QVariant.String))
        fields_stops.append(QgsField("t_start", QVariant.LongLong))
        fields_stops.append(QgsField("t_end", QVariant.LongLong))
        fields_stops.append(QgsField("txt_start", QVariant.String))
        fields_stops.append(QgsField("txt_end", QVariant.String))
        fields_stops.append(QgsField("minutos", QVariant.Double))

        sink_lines, dest_lines = self.parameterAsSink(
            parameters, self.OUTPUT_LINES, context,
            fields_lines, QgsWkbTypes.LineString, target_crs
        )

        sink_stops, dest_stops = self.parameterAsSink(
            parameters, self.OUTPUT_STOPS, context,
            fields_stops, QgsWkbTypes.Point, target_crs
        )

        # Agrupar datos por vehículo
        vehicle_data = defaultdict(list)

        total = layer.featureCount() or 1
        for i, feat in enumerate(layer.getFeatures()):
            if feedback.isCanceled():
                break

            geom = feat.geometry()
            if geom is None or geom.isEmpty():
                continue

            geom_t = QgsGeometry(geom)
            geom_t.transform(transform)
            point = geom_t.asPoint()

            try:
                unit = str(feat["unit"])
                t_ms = int(feat["time"])
                t_str = feat["timeString"]
            except Exception:
                continue

            vehicle_data[unit].append((t_ms, t_str, point))

            feedback.setProgress(int((i / total) * 100))

        # Aquí guardaremos las paradas por vehículo
        stops_by_vehicle = defaultdict(list)

        # ---------------------------------------------------------
        # Procesar cada vehículo
        # ---------------------------------------------------------
        for unit, lista in vehicle_data.items():

            lista.sort(key=lambda x: x[0])

            # Detectar paradas
            consecutivos = []

            for i in range(len(lista)):
                t_curr, t_str_curr, p_curr = lista[i]

                if not consecutivos:
                    consecutivos.append((t_curr, t_str_curr, p_curr))
                    continue

                t_last, _, p_last = consecutivos[-1]
                dist = p_curr.distance(p_last)
                dt = t_curr - t_last

                if dist < dist_max and dt <= tiempo_max:
                    consecutivos.append((t_curr, t_str_curr, p_curr))
                else:
                    parada = self._evaluar_parada(consecutivos, unit, dur_min)
                    if parada:
                        stops_by_vehicle[unit].append(parada)
                    consecutivos = [(t_curr, t_str_curr, p_curr)]

            # Última racha
            parada = self._evaluar_parada(consecutivos, unit, dur_min)
            if parada:
                stops_by_vehicle[unit].append(parada)

            # ---------------------------------------------------------
            # Crear línea con inicio/fin reales basados en paradas
            # ---------------------------------------------------------
            if len(lista) > 1:

                pts = [p[2] for p in lista]

                if stops_by_vehicle[unit]:
                    primera = stops_by_vehicle[unit][0]
                    ultima = stops_by_vehicle[unit][-1]

                    t_start = primera["t_end"]
                    txt_start = primera["txt_end"]

                    t_end = ultima["t_start"]
                    txt_end = ultima["txt_start"]

                else:
                    # Si no hay paradas, usar puntos reales
                    t_start = lista[0][0]
                    txt_start = self._formatear_fecha(lista[0][1])
                    t_end = lista[-1][0]
                    txt_end = self._formatear_fecha(lista[-1][1])

                f_line = QgsFeature(fields_lines)
                f_line.setGeometry(QgsGeometry.fromPolylineXY(pts))
                f_line.setAttributes([
                    unit,
                    t_start,
                    txt_start,
                    t_end,
                    txt_end
                ])
                sink_lines.addFeature(f_line)

        # ---------------------------------------------------------
        # Insertar paradas en la capa final
        # ---------------------------------------------------------
        for unit, paradas in stops_by_vehicle.items():
            for p in paradas:
                f = QgsFeature(fields_stops)
                f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(p["x"], p["y"])))
                f.setAttributes([
                    p["unit"],
                    p["t_start"],
                    p["t_end"],
                    p["txt_start"],
                    p["txt_end"],
                    p["minutos"]
                ])
                sink_stops.addFeature(f)

        return {
            self.OUTPUT_LINES: dest_lines,
            self.OUTPUT_STOPS: dest_stops
        }

    # ---------------------------------------------------------
    def _evaluar_parada(self, lista, unit, dur_min):
        if len(lista) < 2:
            return None

        t_start = lista[0][0]
        t_end = lista[-1][0]
        minutos = (t_end - t_start) / 60000.0

        if minutos < dur_min:
            return None

        avg_x = sum(p[2].x() for p in lista) / len(lista)
        avg_y = sum(p[2].y() for p in lista) / len(lista)

        return {
            "unit": unit,
            "t_start": t_start,
            "t_end": t_end,
            "txt_start": self._formatear_fecha(lista[0][1]),
            "txt_end": self._formatear_fecha(lista[-1][1]),
            "minutos": round(minutos, 1),
            "x": avg_x,
            "y": avg_y
        }

    # ---------------------------------------------------------
    def name(self):
        return "procesar_trazas_gps"

    def displayName(self):
        return "Procesa registro diario posiciones GPS -> Recorrido + Paradas"

    def group(self):
        return "Aquavall - Gest. flota"

    def groupId(self):
        return "aquavall_gest_flotas"

    def createInstance(self):
        return ProcesarTrazasGPS()
