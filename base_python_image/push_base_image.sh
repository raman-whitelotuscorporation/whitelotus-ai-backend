#!/bin/bash
# Build and push base image to registry
# Usage: ./push_base_image.sh <registry> <tag>
# Example: ./push_base_image.sh 123456789.dkr.ecr.eu-central-1.amazonaws.com/whitelotus latest

REGISTRY=${1:-""}
TAG=${2:-"latest"}
IMAGE_NAME="whitelotus-base-python:${TAG}"

echo "Building base image: ${IMAGE_NAME}"
docker build -t "${IMAGE_NAME}" .

if [ -n "$REGISTRY" ]; then
    FULL_TAG="${REGISTRY}/${IMAGE_NAME}"
    docker tag "${IMAGE_NAME}" "${FULL_TAG}"
    docker push "${FULL_TAG}"
    echo "Pushed: ${FULL_TAG}"
fi
