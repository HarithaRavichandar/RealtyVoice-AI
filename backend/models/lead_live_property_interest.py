"""SQLAlchemy models for conversation/lead live property interests and callback links."""

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import relationship

from ..database import Base
from ._time import utc_now


class LeadLivePropertyInterest(Base):
    __tablename__ = "lead_live_property_interests"
    __table_args__ = (
        UniqueConstraint(
            "conversation_id",
            "source",
            "listing_kind",
            "external_id",
            name="uq_conv_live_interest",
        ),
        Index("ix_live_interest_conversation_id", "conversation_id"),
        Index("ix_live_interest_lead_id", "lead_id"),
    )

    interest_id = Column(Integer, primary_key=True, autoincrement=True)
    conversation_id = Column(
        Integer,
        ForeignKey("conversations.conversation_id", ondelete="CASCADE"),
        nullable=False,
    )
    lead_id = Column(
        Integer,
        ForeignKey("leads.lead_id", ondelete="SET NULL"),
        nullable=True,
    )
    source = Column(String, nullable=False)
    listing_kind = Column(String, nullable=False)
    external_id = Column(String, nullable=False)
    source_label = Column(String, nullable=True)
    title = Column(String, nullable=True)
    url = Column(String, nullable=True)
    price = Column(Numeric(precision=14, scale=2), nullable=True)
    price_max = Column(Numeric(precision=14, scale=2), nullable=True)
    currency = Column(String, nullable=True)
    purpose = Column(String, nullable=True)
    location = Column(String, nullable=True)
    configuration = Column(String, nullable=True)
    fetched_at = Column(String, nullable=True)
    cached = Column(Boolean, nullable=True)
    source_message_id = Column(
        Integer,
        ForeignKey("messages.message_id", ondelete="SET NULL"),
        nullable=True,
    )
    status = Column(String, nullable=False, default="interested")
    created_at = Column(DateTime, default=utc_now, nullable=False)
    updated_at = Column(DateTime, default=utc_now, onupdate=utc_now, nullable=False)

    conversation = relationship("Conversation", passive_deletes=True)
    lead = relationship("Lead", passive_deletes=True)
    callback_links = relationship(
        "CallbackLivePropertyInterest",
        back_populates="interest",
        cascade="all, delete-orphan",
    )


class CallbackLivePropertyInterest(Base):
    __tablename__ = "callback_live_property_interests"
    __table_args__ = (
        Index("ix_cb_live_interest_interest_id", "interest_id"),
    )

    callback_id = Column(
        Integer,
        ForeignKey("callback_requests.callback_id", ondelete="CASCADE"),
        primary_key=True,
    )
    interest_id = Column(
        Integer,
        ForeignKey("lead_live_property_interests.interest_id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at = Column(DateTime, default=utc_now, nullable=False)

    callback = relationship("CallbackRequest", passive_deletes=True)
    interest = relationship("LeadLivePropertyInterest", back_populates="callback_links")
