# syntax=docker/dockerfile:1
FROM python:3.13-slim

WORKDIR /app

RUN --mount=type=bind,source=vendor/release,target=/tmp/napcat bash /tmp/napcat/install.sh

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN mkdir -p data && for f in ip2region_v4.xdb ip2region_v6.xdb; do \
        python -c "import sys, urllib.request; urllib.request.urlretrieve(*sys.argv[1:])" \
            "https://raw.githubusercontent.com/lionsoul2014/ip2region/master/data/$f" "data/$f" || exit 1; \
    done

COPY *.py favicon.ico face_config.json country_zh.json all_output_result_kmj.txt sensitive_words.txt start.sh ./
COPY templates ./templates

EXPOSE 7860

CMD ["bash", "start.sh"]
