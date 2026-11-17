"""Cloud Function entry point (phase 2).

Deploy:

    gcloud functions deploy gans-pipeline \\
        --gen2 --runtime=python312 --region=europe-west3 \\
        --source=. --entry-point=gans_pipeline --trigger-http \\
        --no-allow-unauthenticated \\
        --set-env-vars MYSQL_HOST=...,MYSQL_USER=...,MYSQL_DATABASE=gans \\
        --set-secrets 'MYSQL_PASSWORD=gans-mysql-password:latest,OPENWEATHER_API_KEY=openweather-key:latest,RAPIDAPI_KEY=rapidapi-key:latest'

Three deliberate choices in that command:

`--no-allow-unauthenticated`, because a public HTTP endpoint that writes to your
database and spends your API quota is a bill waiting to happen. Cloud Scheduler
invokes it with a service-account OIDC token instead.

`--set-secrets` rather than `--set-env-vars` for the credentials: env vars are
visible to anyone who can describe the function, Secret Manager versions are
not.

`europe-west3` (Frankfurt) to keep the data in the EU, and in the same region as
the Cloud SQL instance — a cross-region hop costs egress and latency on every
single row.
"""
from gans.pipeline import run


def gans_pipeline(request):
    """HTTP entry point. Cloud Scheduler calls this once a day."""
    args = request.args if request is not None else {}
    slugs = [s for s in (args.get("cities", "").split(",") if args else []) if s]
    summary = run(slugs or None,
                  with_weather=(args.get("weather", "1") != "0" if args else True),
                  with_flights=(args.get("flights", "1") != "0" if args else True))
    # Always 200 with the summary: a partial failure is reported in the body so
    # the scheduler does not retry a run that already loaded two of three
    # sources and would duplicate nothing but waste quota.
    return summary, 200, {"Content-Type": "application/json"}
