"""AstroWeather: observing forecast and telescope toolkit."""


def main():
    """Console-script entry point (`astroweather = "astroweather:main"`)."""
    from astroweather.app import main as launch  # imported late so `import astroweather` does not load Qt

    return launch()
