def get_logging_config(log_level: str, json_format: bool, api: bool = False):
    config = {
        "version": 1,
        "disable_existing_loggers": True,
        "formatters": {
            "default": {
                "format": "[%(asctime)s] %(levelname)s in %(module)s - %(name)s: %(message)s",
            },
        },
        "handlers": {
            "console": {
                "level": log_level,
                "class": "logging.StreamHandler",
                "formatter": "default",
            }
        },
    }

    service_loggers = {
        "main": {"level": log_level, "handlers": ["console"]},
        "app": {"level": log_level, "handlers": ["console"]},
        "package": {"level": log_level, "handlers": ["console"]},
        "sharedlib": {"level": log_level, "handlers": ["console"]},
    }

    api_loggers = {
        "multipart": {"level": "ERROR", "handlers": ["console"], "propagate": False},
        "main": {"level": log_level, "handlers": ["console"]},
        "app": {"level": log_level, "handlers": ["console"]},
        "package": {"level": log_level, "handlers": ["console"]},
        "uvicorn": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "uvicorn.error": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "uvicorn.access": {"handlers": ["console"], "level": "ERROR", "propagate": False},
        "sharedlib": {"level": log_level, "handlers": ["console"]},
    }

    config["loggers"] = api_loggers if api else service_loggers
    return config
