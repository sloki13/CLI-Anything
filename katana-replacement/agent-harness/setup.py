from setuptools import setup, find_namespace_packages

setup(
    name="cli-anything-inventory",
    version="0.1.0",
    description="AI-first inventory management CLI — replaces Katana MRP",
    author="sloki13",
    python_requires=">=3.9",
    packages=find_namespace_packages(include=["cli_anything.*"]),
    install_requires=[
        "click>=8.0.0",
        "prompt-toolkit>=3.0.0",
        "requests>=2.28.0",
        "supabase>=2.0.0",
        "python-dateutil>=2.8.0",
        "tabulate>=0.9.0",
        "numpy>=1.24.0",
        "statsmodels>=0.14.0",
    ],
    extras_require={
        "quickbooks": ["python-quickbooks>=0.9.0", "intuit-oauth>=1.0.0"],
    },
    entry_points={
        "console_scripts": [
            "cli-anything-inventory=cli_anything.inventory.inventory_cli:main",
        ],
    },
    classifiers=[
        "Programming Language :: Python :: 3",
        "License :: OSI Approved :: MIT License",
    ],
)
