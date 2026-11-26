"""
conftest.py — shared pytest fixtures for rag service tests.
The RAG service is a RabbitMQ listener (no FastAPI app).
Tests use handler classes and manager functions directly.
"""
import pytest
