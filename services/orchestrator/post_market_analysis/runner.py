from .registry import load_sources
from .analysis import PostMarketAnalyzer
from .summary import PostMarketSummaryBuilder
from lib.logging_util import get_logger
logger = get_logger("post-market-analysis")

# DATA_DIR = "post_market/data"
# os.makedirs(DATA_DIR, exist_ok=True)

def run_post_market_pipeline():
    sources = load_sources()
    analyzer = PostMarketAnalyzer()
    outputs = []
    for src in sources:
        try:
            df = src.run()
            # save_path = os.path.join(
            #     DATA_DIR, f"{src.source_name}_{datetime.date.today().isoformat()}.csv"
            # )
            # df.to_csv(save_path, index=False)
            analysis = analyzer.dispatch(src.source_name, df)
            outputs.append({"source": src.source_name, "rows": len(df), "analysis": analysis})
        except Exception as e:
            logger.error(f"Post-market source {src.source_name} failed: {e}")
    return outputs, analyzer

def build_summary(outputs):
    builder = PostMarketSummaryBuilder()
    return builder.build(outputs)

def run_and_summarize_with_data():
    outputs, analyzer = run_post_market_pipeline()
    return build_summary(outputs), outputs


def run_and_summarize():
    outputs, analyzer = run_post_market_pipeline()
    return build_summary(outputs)