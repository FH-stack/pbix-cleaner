"""pbicleaner – local audit & cleanup toolkit for Power BI projects (PBIP/TMDL first)."""
from .analysis.analyzer import AnalysisOptions, AnalysisResult, analyze, analyze_project
from .loaders.project import load_project

__all__ = ["analyze", "analyze_project", "load_project", "AnalysisOptions", "AnalysisResult"]
__version__ = "0.3.0"
