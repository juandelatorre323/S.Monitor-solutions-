"""Start the time clock server.

    python run.py                 # http://localhost:5000
    HOST=0.0.0.0 PORT=8080 python run.py
"""
import os

from timeclock import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")))
