from fastapi import FastAPI
from config.settings import APP_NAME
from routes.crawl_routes import router as crawl_router
from routes.external_link_routes import router as external_link_router

app = FastAPI(
    title=APP_NAME, description="Website External Link Detection API", version="1.0.0"
)


@app.get("/")
def home():
    return {"message": "External Link Detection System is running", "status": "success"}


@app.get("/health")
def health_check():
    return {"status": "healthy"}


app.include_router(crawl_router)
app.include_router(external_link_router)
