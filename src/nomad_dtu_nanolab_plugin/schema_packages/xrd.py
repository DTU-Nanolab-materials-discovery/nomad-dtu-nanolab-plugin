#
# Copyright The NOMAD Authors.
#
# This file is part of NOMAD. See https://nomad-lab.eu for further info.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#

import xml.etree.ElementTree as ET
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zipfile import BadZipFile, ZipFile

import numpy as np
import plotly.graph_objects as go
from fairmat_readers_xrd import read_rigaku_rasx
from nomad.datamodel.data import Schema
from nomad.datamodel.datamodel import EntryArchive
from nomad.datamodel.metainfo.annotations import ELNAnnotation, ELNComponentEnum
from nomad.datamodel.metainfo.plot import PlotlyFigure, PlotSection
from nomad.metainfo import Package, Quantity, Section, SubSection
from nomad_measurements.mapping.schema import (
    MappingResult,
    RectangularSampleAlignment,
)
from nomad_measurements.utils import merge_sections
from nomad_measurements.xrd.schema import (
    XRayDiffraction,
    XRayTubeSource,
    XRDResult1D,
    XRDSettings,
)
from structlog.stdlib import BoundLogger

from nomad_dtu_nanolab_plugin.categories import DTUNanolabCategory
from nomad_dtu_nanolab_plugin.schema_packages.basesections import (
    DtuNanolabMeasurement,
)

if TYPE_CHECKING:
    from nomad.datamodel.datamodel import EntryArchive
    from structlog.stdlib import BoundLogger

m_package = Package(name='DTU XRD measurement schema')


def _extract_xrd_datetime(file_path: str, logger: 'BoundLogger') -> datetime | None:
    try:
        with ZipFile(file_path) as rasx:
            names = [
                name
                for name in rasx.namelist()
                if name.rsplit('/', 1)[-1].startswith('MesurementConditions')
                and name.endswith('.xml')
            ]
            times = []
            for name in names:
                root = ET.fromstring(rasx.read(name))
                value = root.findtext('.//ScanInformation/StartTime')
                if value:
                    time = datetime.fromisoformat(value.replace('Z', '+00:00'))
                    if time.tzinfo is None:
                        logger.warning(f'XRD scan start time has no timezone: {value}')
                        continue
                    if time.year > 1:
                        times.append(time)
            if times:
                return min(times)
    except (BadZipFile, ET.ParseError, OSError, ValueError) as exc:
        logger.warning(f'Could not read XRD scan start time from {file_path}: {exc}')
        return None
    logger.warning(f'No XRD scan start time found in {file_path}')
    return None


class XRDMappingResult(MappingResult, XRDResult1D, PlotSection):
    m_def = Section()

    def plot_pattern(self) -> None:
        if self.two_theta is None or self.intensity is None:
            return

        figure = go.Figure(
            go.Scatter(
                x=self.two_theta.to('deg').magnitude,
                y=self.intensity.to('').magnitude,
                mode='lines',
                name=self.name,
                hoverlabel=dict(namelength=-1),
            )
        )
        figure.update_layout(
            title=self.name or 'XRD pattern',
            xaxis_title='2<i>theta</i> (deg)',
            yaxis_title='Intensity',
            template='plotly_white',
            hovermode='closest',
            dragmode='zoom',
            xaxis=dict(fixedrange=False),
            yaxis=dict(fixedrange=False, type='log'),
        )
        plot_json = figure.to_plotly_json()
        plot_json['config'] = {'scrollZoom': False}
        self.figures = [PlotlyFigure(label='Pattern', figure=plot_json)]

    def normalize(self, archive: 'EntryArchive', logger: 'BoundLogger') -> None:
        """
        The normalizer for the `XRDMappingResult` class.

        Args:
            archive (EntryArchive): The archive containing the section that is being
            normalized.
            logger (BoundLogger): A structlog logger.
        """
        super().normalize(archive, logger)
        self.plot_pattern()


class DTUXRDMeasurement(XRayDiffraction, DtuNanolabMeasurement, PlotSection, Schema):
    m_def = Section(
        categories=[DTUNanolabCategory],
        links=['http://purl.obolibrary.org/obo/CHMO_0001294'],
        label='XRD Measurement',
    )
    data_files = Quantity(
        type=str,
        shape=['*'],
        description='Data files containing the diffractograms',
        a_eln=ELNAnnotation(
            component=ELNComponentEnum.FileEditQuantity,
        ),
    )
    results = SubSection(
        section_def=XRDMappingResult,
        description='The XRD results.',
        repeats=True,
    )
    sample_alignment = SubSection(
        section_def=RectangularSampleAlignment,
        description='The alignment of the sample.',
    )

    def plot(self) -> None:
        fig = go.Figure()
        result: XRDMappingResult
        for result in self.results:
            fig.add_trace(
                go.Scatter(
                    x=result.two_theta.to('deg').magnitude,
                    y=result.intensity.magnitude,
                    mode='lines',
                    name=result.name,
                    hoverlabel=dict(namelength=-1),
                )
            )

        # Update layout
        fig.update_layout(
            title='XRD Patterns',
            xaxis_title='2<i>theta</i> (deg)',
            yaxis_title='Intensity',
            template='plotly_white',
            hovermode='closest',
            dragmode='zoom',
            xaxis=dict(
                fixedrange=False,
            ),
            yaxis=dict(
                fixedrange=False,
                type='log',
            ),
        )

        plot_json = fig.to_plotly_json()
        plot_json['config'] = dict(
            scrollZoom=False,
        )
        self.figures.append(
            PlotlyFigure(
                label='Patterns',
                figure=plot_json,
            )
        )

        fig2 = go.Figure()

        # Pre-calculate log intensities and cumulative offsets
        log_intensities = []
        offsets = [0]
        cumulative_offset = 0

        OFFSET_FACTOR = 0.3  # Factor to control spacing between patterns
        TT_RANGE = (10, 60)

        for result in self.results:
            log_intensity = np.log10(np.maximum(result.intensity.magnitude, 1e-10))
            log_intensities.append(log_intensity)

            # Filter for 2theta range 10-60 degrees for offset calculation
            two_theta_deg = result.two_theta.to('deg').magnitude
            mask = (two_theta_deg >= TT_RANGE[0]) & (two_theta_deg <= TT_RANGE[1])
            log_intensity_filtered = log_intensity[mask]

            cumulative_offset += (
                log_intensity_filtered.max() - log_intensity_filtered.min()
            ) * OFFSET_FACTOR
            offsets.append(cumulative_offset)

        # Add traces with dynamically calculated offsets
        for i, result in enumerate(self.results):
            fig2.add_trace(
                go.Scatter(
                    x=result.two_theta.to('deg').magnitude,
                    y=log_intensities[i] + offsets[i],
                    mode='lines',
                    name=result.name,
                    hoverlabel=dict(namelength=-1),
                )
            )

        # Update layout
        fig2.update_layout(
            title='XRD Patterns stacked',
            xaxis_title='2<i>theta</i> (deg)',
            yaxis_title='Log(Intensity)',
            template='plotly_white',
            hovermode='closest',
            dragmode='zoom',
            xaxis=dict(
                fixedrange=False,
            ),
            yaxis=dict(
                fixedrange=False,
                type='linear',
            ),
        )

        plot_json2 = fig2.to_plotly_json()
        plot_json2['config'] = dict(
            scrollZoom=False,
        )
        self.figures.append(
            PlotlyFigure(
                label='Patterns',
                figure=plot_json2,
            )
        )

    def write_xrd_data(
        self,
        xrd_dicts: list[dict[str, Any]],
        archive: 'EntryArchive',
        logger: 'BoundLogger',
    ) -> None:
        """
        Write method for populating the `ELNXRayDiffraction` section from a dict.

        Args:
            xrd_dict (Dict[str, Any]): A dictionary with the XRD data.
            archive (EntryArchive): The archive containing the section.
            logger (BoundLogger): A structlog logger.
        """
        results = []
        source_dict = {}
        for xrd_dict in xrd_dicts:
            metadata_dict: dict = xrd_dict.get('metadata', {})
            new_source_dict: dict = metadata_dict.get('source', {})
            if source_dict and source_dict != new_source_dict:
                logger.warning('Different sources in the same measurement')
            source_dict = new_source_dict

            scan_type = metadata_dict.get('scan_type', None)
            if scan_type != 'line':
                logger.error(f'Unsupported scan type: "{scan_type}"')
            x_coordinates = xrd_dict.get('X')
            y_coordinates = xrd_dict.get('Y')
            x_absolute = (
                x_coordinates[0]
                if x_coordinates is not None and len(x_coordinates) > 0
                else 0
            )
            y_absolute = (
                y_coordinates[0]
                if y_coordinates is not None and len(y_coordinates) > 0
                else 0
            )
            result = XRDMappingResult(
                intensity=xrd_dict.get('intensity', None),
                two_theta=xrd_dict.get('2Theta', None),
                omega=xrd_dict.get('Omega', None),
                chi=xrd_dict.get('Chi', None),
                phi=xrd_dict.get('Phi', None),
                scan_axis=metadata_dict.get('scan_axis', None),
                integration_time=xrd_dict.get('countTime', None),
                x_absolute=x_absolute,
                y_absolute=y_absolute,
            )

            # fig3 = go.Figure()

            # fig3.add_trace(
            #    go.Scatter(
            #        x=xrd_dict.get('2Theta', None),
            #        y=xrd_dict.get('intensity', None),
            #        mode='lines',
            #        name=result.name,
            #    )
            # )

            # Update layout
            # fig3.update_layout(
            #    title='XRD Patterns stacked',
            #    xaxis_title='2<i>theta</i> (deg)',
            #    yaxis_title='Intensity',
            #    template='plotly_white',
            #    hovermode='closest',
            #    dragmode='zoom',
            #    xaxis=dict(
            #        fixedrange=False,
            #    ),
            #    yaxis=dict(
            #        fixedrange=False,
            #        type='log',
            #    ),
            # )

            # plot_json3 = fig3.to_plotly_json()
            # plot_json3['config'] = dict(
            #    scrollZoom=False,
            # )

            # there is some problem here but what is the solution?
            # result.figures = []
            # result.figures.append(
            # PlotlyFigure(
            #    label='Patterns',
            #    figure=plot_json3,
            #    )
            # )
            result.normalize(archive, logger)
            results.append(result)

        source = XRayTubeSource(
            xray_tube_material=source_dict.get('anode_material', None),
            kalpha_one=source_dict.get('kAlpha1', None),
            kalpha_two=source_dict.get('kAlpha2', None),
            ratio_kalphatwo_kalphaone=source_dict.get('ratioKAlpha2KAlpha1', None),
            kbeta=source_dict.get('kBeta', None),
            xray_tube_voltage=source_dict.get('voltage', None),
            xray_tube_current=source_dict.get('current', None),
        )
        source.normalize(archive, logger)

        xrd_settings = XRDSettings(source=source)
        xrd_settings.normalize(archive, logger)

        samples = []

        xrd = DTUXRDMeasurement(
            results=results,
            xrd_settings=xrd_settings,
            samples=samples,
        )
        merge_sections(self, xrd, logger)

    def normalize(self, archive: 'EntryArchive', logger: 'BoundLogger') -> None:
        """
        The normalize function of the `DTUXRDMeasurement` section.

        Args:
            archive (EntryArchive): The archive containing the section that is being
            normalized.
            logger (BoundLogger): A structlog logger.
        """

        if self.location is None:
            self.location = 'DTU Nanolab XRD measurement'

        if self.data_files:
            self.add_sample_reference(self.data_files[0], 'XRD', archive, logger)
            file_data = []
            start_times = []
            for file_path in self.data_files:
                with archive.m_context.raw_file(file_path) as file:
                    file_data.append(read_rigaku_rasx(file.name, logger))
                    start_time = _extract_xrd_datetime(file.name, logger)
                    if start_time is not None:
                        start_times.append(start_time)
            self.write_xrd_data(file_data, archive, logger)
            if start_times:
                self.datetime = min(start_times)

        super().normalize(archive, logger)

        self.figures = []
        self.plot()


m_package.__init_metainfo__()
