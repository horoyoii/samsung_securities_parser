from setuptools import setup, find_packages

setup(
    name="samsung-securities-parser",
    version="0.1.0",
    packages=find_packages(),
    install_requires=[
        "pdfplumber>=0.10.0",
    ],
    author="AI Man Hedge Fund",
    description="Samsung Securities PDF Parser",
)
